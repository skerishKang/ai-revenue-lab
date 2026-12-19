"""#9824 후속: 답의 출처가 저장·불러오기에도 남는지 — 서버 계약.

실시간 답은 검증된 출처 목록을 실어 보내지만, 저장된 답을 다시 열면
출처 요약이 사라졌다(581 확인 d). 계약:

  - append_exchange에 실어 보낸 assistant 출처는 불러오기 응답에
    그대로 남고, 잘못된 항목은 버려지며 상한으로 잘린다.
  - 출처가 없는 턴은 종전 응답 모양(출처 키 없음)을 유지한다.
  - 마이그레이션 168이 없는 DB에서도 턴 저장은 실패하지 않고
    출처만 빠진 채 종전 모양으로 읽힌다.
"""
from __future__ import annotations

import logging
import sqlite3

import pytest

from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.history_sources import conversation_log_ref
from _support.b66_conversation_isolation import (
    D1Sqlite,
    MIGRATIONS,
    OWNER,
    setup_database,
)

SOURCES = [
    {"url": "https://example.com/a", "title": "출처 가", "retrieved_at": "2026-12-12T00:00:00Z"},
    {"url": "http://example.com/b", "title": "출처 나", "retrieved_at": "2026-12-12T01:00:00Z"},
]


def database(with_sources_migration: bool) -> sqlite3.Connection:
    db = setup_database()
    if with_sources_migration:
        db.executescript((MIGRATIONS / "168_messages_sources.sql").read_text(encoding="utf8"))
    return db


def store(db: sqlite3.Connection) -> D1HistoryStore:
    return D1HistoryStore(D1Sqlite(db))


@pytest.mark.asyncio
async def test_assistant_sources_survive_save_and_load():
    db = database(True)
    s = store(db)
    cid = await s.append_exchange(
        OWNER, None, "인구 알려줘", "서울 [1] 부산 [2]", product_scope=PRODUCT_SCOPE_CHAT,
        assistant_sources=SOURCES,
    )
    detail = await s.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert detail is not None
    user_msg, assistant_msg = detail["messages"]
    assert "sources" not in user_msg
    assert assistant_msg["sources"] == SOURCES
    db.close()


@pytest.mark.asyncio
async def test_invalid_source_items_are_dropped_and_bounded():
    db = database(True)
    s = store(db)
    messy = [
        {"url": "https://example.com/ok", "title": "정상", "retrieved_at": "2026-12-12"},
        {"url": "ftp://example.com/no", "title": "잘못된 방식", "retrieved_at": "2026-12-12"},
        {"url": "", "title": "빈 주소", "retrieved_at": "2026-12-12"},
        "문자열 항목",
        {"url": "https://example.com/long", "title": "가" * 500, "retrieved_at": "2026-12-12"},
    ]
    cid = await s.append_exchange(
        OWNER, None, "질문", "답 [1]", product_scope=PRODUCT_SCOPE_CHAT,
        assistant_sources=messy,
    )
    detail = await s.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    sources = detail["messages"][1]["sources"]
    assert [item["url"] for item in sources] == [
        "https://example.com/ok", "https://example.com/long",
    ]
    assert len(sources[1]["title"]) <= 200
    db.close()


@pytest.mark.asyncio
async def test_turn_without_sources_keeps_old_shape():
    db = database(True)
    s = store(db)
    cid = await s.append_exchange(
        OWNER, None, "질문", "출처 없는 답", product_scope=PRODUCT_SCOPE_CHAT,
    )
    detail = await s.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert all("sources" not in message for message in detail["messages"])
    db.close()


@pytest.mark.asyncio
async def test_unmigrated_database_still_saves_turn_without_sources(caplog):
    db = database(False)
    s = store(db)
    with caplog.at_level(logging.WARNING, logger="app.history_store_conversations"):
        cid = await s.append_exchange(
            OWNER, None, "인구 알려줘", "서울 [1] 부산 [2]", product_scope=PRODUCT_SCOPE_CHAT,
            assistant_sources=SOURCES,
        )
    detail = await s.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert detail is not None
    assert detail["messages"][1]["content"] == "서울 [1] 부산 [2]"
    assert all("sources" not in message for message in detail["messages"])
    # 칸 없음 오류는 조용히 넘긴다: 출처 저장 경고가 없어야 한다.
    assert not [r for r in caplog.records if "assistant sources save skipped" in r.getMessage()]
    db.close()


@pytest.mark.asyncio
async def test_sources_update_other_error_warns_once_but_turn_is_saved(caplog):
    db = database(True)
    s = store(db)
    real_run = s._run

    async def failing_run(sql, *values):
        if sql.startswith("UPDATE messages SET sources="):
            raise RuntimeError("boom https://example.com/a 서울 본문")
        return await real_run(sql, *values)

    s._run = failing_run  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING, logger="app.history_store_conversations"):
        cid = await s.append_exchange(
            OWNER, None, "인구 알려줘", "서울 [1] 부산 [2]", product_scope=PRODUCT_SCOPE_CHAT,
            assistant_sources=SOURCES,
        )
    detail = await s.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert detail is not None
    assert detail["messages"][1]["content"] == "서울 [1] 부산 [2]"
    assert "sources" not in detail["messages"][1]
    warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and "assistant sources save skipped" in r.getMessage()
    ]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "RuntimeError" in message
    assert conversation_log_ref(cid) in message
    assert cid not in message
    assert "example.com" not in message
    assert "서울" not in message
    db.close()
