"""최근 대화 목록: 페이지, 외부 AI 작업 묶음, 예전 호출 호환.

스토어는 실제 SQLite(마이그레이션 적용) 위의 D1HistoryStore이고, 라우트는 ASGI 클라이언트다.
모든 시험은 정해진 개수의 대화와 정해진 개수의 페이지로 끝난다.
"""
from __future__ import annotations

import sqlite3
from dataclasses import replace

import httpx
import pytest

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.history_conversation_page import (
    ConversationCursorError, TOOL_CONVERSATION_PREFIXES, decode_conversation_cursor,
    encode_conversation_cursor, is_tool_conversation_title,
)
from app.main import create_app
import padiem_ai_core.tier_limits as tier_limits
from _support.b66_conversation_isolation import (
    D1Sqlite, MIGRATIONS, OTHER_OWNER, OWNER, setup_database,
)

SESSION_SECRET = "phase9-session-secret-not-a-real-credential-000000"
TOOL_TITLE = "외부 AI 도구 요청: pc_read"
CONNECTOR_TITLE = "외부 AI PC 작업"


def settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock", auth_mode="google", public_base_url="https://chat.example.test",
        google_client_id="phase9-client.apps.googleusercontent.com",
        google_client_secret="unit-test-google-secret", session_secret=SESSION_SECRET,
        session_max_age_seconds=3600,
    )


def database(with_pin: bool = True) -> sqlite3.Connection:
    db = setup_database()
    if with_pin:
        db.executescript((MIGRATIONS / "104_conversation_pinned.sql").read_text(encoding="utf8"))
    return db


async def add(store, db, owner, title, minute):
    """한 대화를 만들고 최근 순서를 분 단위로 고정한다(같은 밀리초 동점을 피한다)."""
    cid = await store.append_exchange(owner, None, title, "응답", product_scope=PRODUCT_SCOPE_CHAT)
    db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (f"2026-11-08T10:{minute:02d}:00Z", cid))
    db.commit()
    return cid


def unlimited(store):
    async def limits(_owner, _scope=PRODUCT_SCOPE_CHAT):
        return replace(tier_limits.MEMBER_LIMITS, chat_recent_conversations=None)

    store._history_tier_limits = limits


async def pages(store, owner, *, limit, kind="chat"):
    seen, cursor, guard = [], None, 0
    while guard < 20:
        guard += 1
        rows, cursor = await store.list_conversations_page(
            owner, product_scope=PRODUCT_SCOPE_CHAT, limit=limit, cursor=cursor, kind=kind)
        seen.append([row["id"] for row in rows])
        if cursor is None:
            return seen
    raise AssertionError("page walk did not end")


@pytest.mark.asyncio
async def test_pages_walk_the_list_once_newest_first_without_repeats():
    db = database()
    store = D1HistoryStore(D1Sqlite(db))
    ids = [await add(store, db, OWNER, f"대화 {n}", n) for n in range(25)]
    walked = await pages(store, OWNER, limit=10)
    assert [len(page) for page in walked] == [10, 10, 5]
    flat = [cid for page in walked for cid in page]
    assert flat == list(reversed(ids))  # 최근 수정 순 그대로, 겹침·누락 없음
    db.close()


@pytest.mark.asyncio
async def test_pinned_rows_come_first_and_stay_in_order_across_page_edges():
    db = database()
    store = D1HistoryStore(D1Sqlite(db))
    ids = [await add(store, db, OWNER, f"대화 {n}", n) for n in range(9)]
    for index in (0, 4):  # 오래된 대화 둘을 고정
        db.execute("UPDATE conversations SET pinned=1 WHERE id=?", (ids[index],))
    db.commit()
    flat = [cid for page in await pages(store, OWNER, limit=2) for cid in page]
    assert flat[:2] == [ids[4], ids[0]]
    assert flat[2:] == [ids[n] for n in (8, 7, 6, 5, 3, 2, 1)]
    db.close()


@pytest.mark.asyncio
async def test_same_timestamp_rows_are_split_by_id_so_no_row_repeats_or_vanishes():
    db = database()
    store = D1HistoryStore(D1Sqlite(db))
    ids = [await add(store, db, OWNER, f"같은 시각 {n}", 5) for n in range(7)]
    flat = [cid for page in await pages(store, OWNER, limit=3) for cid in page]
    assert sorted(flat) == sorted(ids) and len(flat) == len(set(flat)) == 7
    db.close()


@pytest.mark.asyncio
async def test_external_ai_work_is_split_out_by_kind_and_nothing_is_deleted():
    db = database()
    store = D1HistoryStore(D1Sqlite(db))
    chat = [await add(store, db, OWNER, f"대화 {n}", n) for n in range(5)]
    tool = [await add(store, db, OWNER, TOOL_TITLE + str(n), 10 + n) for n in range(4)]
    tool += [await add(store, db, OWNER, CONNECTOR_TITLE, 20 + n) for n in range(3)]
    unlimited(store)
    only_chat = [cid for page in await pages(store, OWNER, limit=20, kind="chat") for cid in page]
    only_tool = [cid for page in await pages(store, OWNER, limit=20, kind="tool") for cid in page]
    everything = [cid for page in await pages(store, OWNER, limit=20, kind="all") for cid in page]
    assert set(only_chat) == set(chat) and set(only_tool) == set(tool)
    assert set(everything) == set(chat) | set(tool) and len(everything) == 12
    assert db.execute("SELECT count(*) FROM conversations WHERE user_id=?", (OWNER,)).fetchone()[0] == 12
    db.close()


@pytest.mark.asyncio
async def test_a_member_never_pages_past_the_recent_conversation_cap():
    db = database()
    store = D1HistoryStore(D1Sqlite(db))
    for n in range(45):
        await add(store, db, OTHER_OWNER, f"대화 {n}", n)
    walked = await pages(store, OTHER_OWNER, limit=20)
    assert [len(page) for page in walked] == [20, 10]  # 상한 30, 이어 받아도 넘지 않는다
    unlimited(store)
    walked = await pages(store, OTHER_OWNER, limit=20)
    assert [len(page) for page in walked] == [20, 20, 5]
    db.close()


@pytest.mark.asyncio
async def test_a_cursor_never_shows_another_owners_rows():
    db = database()
    store = D1HistoryStore(D1Sqlite(db))
    for n in range(6):
        await add(store, db, OWNER, f"내 대화 {n}", n)
        await add(store, db, OTHER_OWNER, f"남의 대화 {n}", n)
    _, cursor = await store.list_conversations_page(OWNER, product_scope=PRODUCT_SCOPE_CHAT, limit=2, kind="chat")
    rows, _ = await store.list_conversations_page(
        OTHER_OWNER, product_scope=PRODUCT_SCOPE_CHAT, limit=20, cursor=cursor, kind="chat")
    assert rows and all(row["title"].startswith("남의 대화") for row in rows)
    db.close()


@pytest.mark.asyncio
async def test_database_without_migration_104_pages_too():
    db = database(with_pin=False)
    store = D1HistoryStore(D1Sqlite(db))
    ids = [await add(store, db, OWNER, f"대화 {n}", n) for n in range(7)]
    flat = [cid for page in await pages(store, OWNER, limit=3) for cid in page]
    assert flat == list(reversed(ids))
    db.close()


def test_cursor_codec_rejects_anything_this_store_did_not_issue():
    token = encode_conversation_cursor(True, "2026-11-08T10:00:00Z", "chat_" + "a" * 32, 20)
    assert decode_conversation_cursor(token) == (1, "2026-11-08T10:00:00Z", "chat_" + "a" * 32, 20)
    for bad in (None, "", "not-base64!", "e30", "x" * 600, token[:-3]):
        with pytest.raises(ConversationCursorError):
            decode_conversation_cursor(bad)


def test_the_two_connector_title_forms_are_external_ai_work_and_plain_titles_are_not():
    assert TOOL_CONVERSATION_PREFIXES == ("외부 AI 도구 요청", "외부 AI PC 작업")
    assert is_tool_conversation_title(TOOL_TITLE) and is_tool_conversation_title(CONNECTOR_TITLE)
    assert not is_tool_conversation_title("외부 AI 이야기") and not is_tool_conversation_title(None)


# ---------------------------------------------------------------- 라우트


@pytest.fixture()
def app_rig():
    db = database()
    store = D1HistoryStore(D1Sqlite(db))
    yield create_app(settings(), history_store=store), store, db
    db.close()


def client_for(app, owner):
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://chat.example.test")
    token = create_session_token(settings(), owner, canonical_session_id="session_test_a")
    client.cookies.set(SESSION_COOKIE, token, domain="chat.example.test", path="/")
    return client


@pytest.mark.asyncio
async def test_first_page_is_twenty_with_a_cursor_and_says_whether_external_work_exists(app_rig):
    app, store, db = app_rig
    unlimited(store)
    for n in range(23):
        await add(store, db, OWNER, f"대화 {n}", n)
    for n in range(3):
        await add(store, db, OWNER, CONNECTOR_TITLE, 30 + n)
    async with client_for(app, OWNER) as client:
        first = (await client.get("/api/conversations?kind=chat&limit=20")).json()
        assert len(first["conversations"]) == 20 and first["next_cursor"] and first["has_tool"] is True
        assert all(not row["title"].startswith("외부 AI") for row in first["conversations"])
        second = (await client.get("/api/conversations?kind=chat&limit=20&cursor=" + first["next_cursor"])).json()
        assert len(second["conversations"]) == 3 and second["next_cursor"] is None and "has_tool" not in second
        tools = (await client.get("/api/conversations?kind=tool&limit=20")).json()
        assert len(tools["conversations"]) == 3 and tools["next_cursor"] is None


@pytest.mark.asyncio
async def test_without_external_work_the_group_flag_is_false(app_rig):
    app, store, db = app_rig
    await add(store, db, OWNER, "대화", 1)
    async with client_for(app, OWNER) as client:
        body = (await client.get("/api/conversations?kind=chat&limit=20")).json()
        assert body["has_tool"] is False and len(body["conversations"]) == 1


@pytest.mark.asyncio
async def test_a_call_with_no_paging_arguments_still_answers_the_whole_list(app_rig):
    app, store, db = app_rig
    unlimited(store)
    for n in range(25):
        await add(store, db, OWNER, f"대화 {n}", n)
    await add(store, db, OWNER, TOOL_TITLE, 40)
    async with client_for(app, OWNER) as client:
        body = (await client.get("/api/conversations")).json()
        assert set(body) == {"conversations"} and len(body["conversations"]) == 26


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["limit=0", "limit=51", "limit=abc", "kind=other", "cursor=bad", "kind=chat&cursor=e30"])
async def test_bad_paging_arguments_are_refused_without_echo(app_rig, query):
    app, _store, _db = app_rig
    async with client_for(app, OWNER) as client:
        refused = await client.get("/api/conversations?" + query)
        assert refused.status_code == 400
        assert query.split("=")[-1] not in refused.text or query.endswith("=0")
