"""#9632 후속: 실패 안내 문구는 모델 맥락·지난 대화 참조·계정 검색에 들어가지 않는다.

사용자 질문은 유지한다. 같은 세션에서 실패했을 때도 질문은 맥락에 남고
답변 문구만 없으므로, 새로고침 복원도 같은 모양을 지켜야 한다.
"""
from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

from app.chat_failed_turn import COPY_STALLED, category_for_copy, save_failed_exchange
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.history_reference import maybe_history_reference

USER_ID = "usr_" + "7" * 32
USER_TEXT = "맥락 제외 시험 질문"


def _store() -> D1HistoryStore:
    db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript(
        "CREATE TABLE conversations (id TEXT PRIMARY KEY, user_id TEXT, "
        "project_id TEXT, title TEXT, product_scope TEXT NOT NULL DEFAULT 'b62-chat', created_at TEXT, updated_at TEXT, "
        "deleted_at TEXT);"
        "CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, "
        "sequence_number INTEGER, role TEXT, content TEXT, created_at TEXT);"
    )
    return D1HistoryStore(SqliteD1(db))


async def _seed_failed(store: D1HistoryStore) -> str:
    cid = await save_failed_exchange(store, USER_ID, None, USER_TEXT, COPY_STALLED)
    assert cid
    await store.append_exchange(
        USER_ID, cid, "후속 질문", "정상 답변", product_scope=PRODUCT_SCOPE_CHAT,
    )
    return cid


def test_category_for_copy_distinguishes_only_failed_copies():
    assert category_for_copy(COPY_STALLED) == "model_stalled"
    assert category_for_copy("정상 답변") is None
    assert category_for_copy(None) is None


def test_model_context_excludes_failed_copy_but_keeps_user_question():
    store = _store()

    async def run():
        cid = await _seed_failed(store)
        context = await store.get_conversation_model_context(
            USER_ID, cid, product_scope=PRODUCT_SCOPE_CHAT,
        )
        return context["messages"]

    assert asyncio.run(run()) == [
        {"role": "user", "content": USER_TEXT},
        {"role": "user", "content": "후속 질문"},
        {"role": "assistant", "content": "정상 답변"},
    ]


def test_search_does_not_match_failed_copy_but_matches_user_question():
    store = _store()

    async def run():
        cid = await _seed_failed(store)
        by_copy = await store.search_conversations(
            USER_ID, "모델 응답이 멈췄습니다", product_scope=PRODUCT_SCOPE_CHAT,
        )
        by_question = await store.search_conversations(
            USER_ID, "맥락 제외 시험", product_scope=PRODUCT_SCOPE_CHAT,
        )
        return by_copy, by_question, cid

    by_copy, by_question, cid = asyncio.run(run())
    assert by_copy == []
    assert [hit["id"] for hit in by_question] == [cid]


def test_history_reference_omits_failed_copy_but_keeps_user_question(monkeypatch):
    store = _store()
    cid = asyncio.run(_seed_failed(store))

    import app.history_reference as ref

    monkeypatch.setattr(ref, "auth_ready", lambda request: True)
    monkeypatch.setattr(ref, "current_user_id", lambda request: USER_ID)

    async def _limits(request, uid):
        from padiem_ai_core.tier_limits import MEMBER_LIMITS

        return MEMBER_LIMITS

    monkeypatch.setattr(ref, "verified_pc_tool_limits", _limits)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=store)))
    failure, _source, combined = asyncio.run(
        maybe_history_reference(request, {"history_reference": cid}, "chat_" + "0" * 32, "")
    )
    assert failure is None
    assert COPY_STALLED not in combined
    assert USER_TEXT in combined
    assert "정상 답변" in combined
