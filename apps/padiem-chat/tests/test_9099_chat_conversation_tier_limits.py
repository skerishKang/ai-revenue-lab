"""#9099: owner-scoped conversation bounds use the verified grade row."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

from app import member_grade_access
from app.history import (
    D1HistoryStore, HISTORY_PREVIEW_SUFFIX, PRODUCT_SCOPE_B66, PRODUCT_SCOPE_CHAT,
)
from app.history_grade_binding import bind_history_grade
from app.history_constants import MAX_HISTORY_MESSAGE_CHARS
import padiem_ai_core.pc_tool_limits as pc_tool_limits
import padiem_ai_core.tier_limits as tier_limits
from _support.b66_conversation_isolation import D1Sqlite, OWNER, OTHER_OWNER, setup_database


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


class _Bucket:
    """Private R2 double: records what the store writes, never reads."""

    def __init__(self):
        self.objects = {}

    async def put(self, key, payload, **_kwargs):
        self.objects[key] = bytes(payload)

    async def get(self, key):
        data = self.objects.get(key)
        return None if data is None else SimpleNamespace(
            size=len(data), arrayBuffer=lambda: data,
        )

    async def delete(self, key):
        self.objects.pop(key, None)



def _fixture(monkeypatch):
    db = setup_database()
    store = D1HistoryStore(D1Sqlite(db))
    app = SimpleNamespace(state=SimpleNamespace(history_store=store))
    async def verified(_request, uid):
        return uid == OWNER
    monkeypatch.setattr(member_grade_access, "is_model_admin", verified)
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    bind_history_grade(app, store)
    return db, store, app


def test_conversation_count_preserves_members_and_b66(monkeypatch):
    db, store, _ = _fixture(monkeypatch)
    async def scenario():
        for owner, scope in ((OWNER, PRODUCT_SCOPE_CHAT), (OTHER_OWNER, PRODUCT_SCOPE_CHAT),
                             (OWNER, PRODUCT_SCOPE_B66)):
            for index in range(35):
                await store.append_exchange(owner, None, f"turn {index}", "answer", product_scope=scope)
        admin = await store.list_conversations(OWNER, product_scope=PRODUCT_SCOPE_CHAT)
        member = await store.list_conversations(OTHER_OWNER, product_scope=PRODUCT_SCOPE_CHAT)
        b66 = await store.list_conversations(OWNER, product_scope=PRODUCT_SCOPE_B66)
        assert len(admin) == 35
        assert len(member) == len(b66) == 30
        assert not ({row["id"] for row in admin} & {row["id"] for row in member})
        assert len(await store.list_conversations(OWNER, product_scope=PRODUCT_SCOPE_CHAT, limit=2)) == 2
        assert len(await store.list_conversations(OTHER_OWNER, product_scope=PRODUCT_SCOPE_CHAT, limit=35)) == 30
        project = await store.create_project(OWNER, "project", "")
        for index in range(35):
            await store.append_exchange(OWNER, None, f"project {index}", "answer", project_id=project.id, product_scope=PRODUCT_SCOPE_CHAT)
        assert len(await store.list_project_conversations(OWNER, project.id, product_scope=PRODUCT_SCOPE_CHAT)) == 35
        assert await store.list_project_conversations(OTHER_OWNER, project.id, product_scope=PRODUCT_SCOPE_CHAT) == []
        member_project = await store.create_project(OTHER_OWNER, "project", "")
        for index in range(35):
            await store.append_exchange(OTHER_OWNER, None, f"project {index}", "answer", project_id=member_project.id, product_scope=PRODUCT_SCOPE_CHAT)
        assert len(await store.list_project_conversations(OTHER_OWNER, member_project.id, product_scope=PRODUCT_SCOPE_CHAT)) == 30
        assert len(await store.list_project_conversations(OWNER, project.id, product_scope=PRODUCT_SCOPE_CHAT, limit=2)) == 2
        assert len(await store.list_project_conversations(OTHER_OWNER, member_project.id, product_scope=PRODUCT_SCOPE_CHAT, limit=35)) == 30
    try:
        _run(scenario())
    finally:
        db.close()


def test_unverified_or_absent_grade_cannot_remove_limits():
    db = setup_database()
    store = D1HistoryStore(D1Sqlite(db))
    async def scenario():
        assert await store._history_tier_limits(OWNER) is tier_limits.MEMBER_LIMITS
        async def copied(_owner):
            return replace(pc_tool_limits.ADMIN_LIMITS)
        store._verified_pc_limits_for_owner = copied
        assert await store._history_tier_limits(OWNER) is tier_limits.MEMBER_LIMITS
        assert tier_limits.ADMIN_LIMITS.chat_recent_conversations is None
        assert tier_limits.MEMBER_LIMITS.chat_recent_conversations == 30
    try:
        _run(scenario())
    finally:
        db.close()


def test_lazy_history_proxy_is_not_initialized_by_app_binding():
    class LazyStore:
        def __getattr__(self, name):
            raise AssertionError("app creation must not initialize a SQLite connection")

    bind_history_grade(SimpleNamespace(state=SimpleNamespace()), LazyStore())


def _long_message(chars: int) -> str:
    head = "관리자 긴 메시지 "
    return (head * (chars // len(head))) + "끝"


def test_verified_admin_message_over_8000_is_saved_and_read_whole(monkeypatch):
    """#9099: an admin's message is not cut at the member value, and no dead
    R2 copy is written for text the D1 row already holds."""
    db, store, _ = _fixture(monkeypatch)
    store.full_context_bucket = _Bucket()
    text = _long_message(9500)
    assert len(text) > 8000
    async def scenario():
        cid = await store.append_exchange(OWNER, None, text, "짧은 답", product_scope=PRODUCT_SCOPE_CHAT)
        conv = await store.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
        assert conv["messages"][0]["content"] == text
        assert not conv["messages"][0]["content"].endswith(HISTORY_PREVIEW_SUFFIX)
        context = await store.get_conversation_model_context(
            OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT,
        )
        assert context["messages"][0]["content"] == text
        assert store.full_context_bucket.objects == {}
    try:
        _run(scenario())
    finally:
        db.close()


def test_member_message_keeps_the_current_8000_preview(monkeypatch):
    """#9099: the member value is unchanged — 8000 with the preview suffix, and
    the full original still lands in private R2 for the model context."""
    db, store, _ = _fixture(monkeypatch)
    bucket = _Bucket()
    store.full_context_bucket = bucket
    text = _long_message(9500)
    assert (MAX_HISTORY_MESSAGE_CHARS == tier_limits.MEMBER_LIMITS.ui_chat_message_chars == 8000)
    async def scenario():
        cid = await store.append_exchange(OTHER_OWNER, None, text, "답", product_scope=PRODUCT_SCOPE_CHAT)
        conv = await store.get_conversation(OTHER_OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
        stored = conv["messages"][0]["content"]
        assert len(stored) == 8000 and stored.endswith(HISTORY_PREVIEW_SUFFIX)
        assert list(bucket.objects.values()) == [text.encode("utf-8")]
    try:
        _run(scenario())
    finally:
        db.close()


def test_failed_grade_lookup_saves_the_member_preview(monkeypatch):
    """#9099: an unreadable grade is the member row, never the admin row."""
    db, store, _ = _fixture(monkeypatch)
    store.full_context_bucket = _Bucket()
    async def unavailable(_user_id):
        raise RuntimeError("grade lookup unavailable")
    store._verified_pc_limits_for_owner = unavailable
    text = _long_message(9500)
    async def scenario():
        cid = await store.append_exchange(OWNER, None, text, "답", product_scope=PRODUCT_SCOPE_CHAT)
        conv = await store.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
        stored = conv["messages"][0]["content"]
        assert len(stored) == 8000 and stored.endswith(HISTORY_PREVIEW_SUFFIX)
    try:
        _run(scenario())
    finally:
        db.close()


def test_verified_admin_message_near_the_d1_row_limit_is_whole(monkeypatch):
    """#9099: the only ceiling past the member value is physical. A 1.9 MB
    message is stored and read back whole; this local SQLite does not enforce
    Cloudflare D1's 2,000,000-byte row limit, so the test proves the product
    does not truncate below it, not that D1 accepts it."""
    db, store, _ = _fixture(monkeypatch)
    text = "a" * 1_900_000
    async def scenario():
        cid = await store.append_exchange(OWNER, None, text, "답", product_scope=PRODUCT_SCOPE_CHAT)
        conv = await store.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
        assert conv["messages"][0]["content"] == text
    try:
        _run(scenario())
    finally:
        db.close()
