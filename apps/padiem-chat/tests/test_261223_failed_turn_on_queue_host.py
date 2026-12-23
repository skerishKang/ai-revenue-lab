"""운영 호스트의 저장소(큐로 넘기는 겉 저장소)에서도 실패 턴·부분 답 저장이 그대로 되는지 본다.

운영에서는 history_store 가 QueueForwardingHistoryStore 로 감싸진다. 대화 행을 고치는
도우미 이름이 이 겉 저장소에서 막히면, 실패한 답이 완료로 저장되고 다시 시도한 질문이
두 번 남는다. 같은 순서를 안쪽 저장소와 겉 저장소에서 돌려 결과가 같은지 비교한다.
"""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from _support.migrated_db_template import apply_copied_migrations
from app import chat_failed_turn as turns
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.queue_store_proxy import QueueForwardingHistoryStore

USER_ID = "usr_" + "3" * 32


class _NoQueueCalls:
    async def call(self, method, **_arguments):
        raise AssertionError("대화 저장이 PC 큐를 부르면 안 된다: " + method)


def _stores(wrapped: bool):
    connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    apply_copied_migrations(connection)
    connection.execute("PRAGMA foreign_keys = OFF")  # the Chat host does not enforce them
    inner = D1HistoryStore(SqliteD1(connection))
    return connection, QueueForwardingHistoryStore(inner, _NoQueueCalls()) if wrapped else inner


def _rows(connection, conversation_id):
    return [
        (row["role"], row["content"], row["status"])
        for row in connection.execute(
            "SELECT role, content, status FROM messages WHERE conversation_id=? "
            "ORDER BY sequence_number", (conversation_id,))
    ]


@pytest.mark.no_model
@pytest.mark.parametrize("wrapped", [False, True], ids=["inner-store", "queue-host-store"])
def test_a_failed_turn_is_marked_and_replaced_by_the_retry(wrapped):
    connection, store = _stores(wrapped)

    async def scenario():
        saved = await turns.save_failed_exchange(store, USER_ID, None, "질문", turns.COPY_GENERIC)
        failed = _rows(connection, saved)
        await turns.save_success_exchange(store, USER_ID, saved, "질문", "다시 받은 답")
        return failed, _rows(connection, saved)

    failed, retried = asyncio.run(scenario())
    assert failed == [("user", "질문", "complete"), ("assistant", turns.COPY_GENERIC, "failed")]
    assert retried == [("user", "질문", "complete"), ("assistant", "다시 받은 답", "complete")]


@pytest.mark.no_model
@pytest.mark.parametrize("wrapped", [False, True], ids=["inner-store", "queue-host-store"])
def test_a_partial_answer_grows_and_completes_in_place(wrapped):
    connection, store = _stores(wrapped)

    async def scenario():
        saved = await turns.save_partial_exchange(store, USER_ID, None, "질문", "앞부분")
        notice: dict[str, bool] = {}
        await turns.save_partial_exchange(
            store, USER_ID, saved, "질문", "앞부분과 더 받은 글", failure_sink=notice)
        grown = _rows(connection, saved)
        await turns.save_success_exchange(store, USER_ID, saved, "질문", "끝까지 받은 답")
        return notice, grown, _rows(connection, saved)

    notice, grown, finished = asyncio.run(scenario())
    assert notice == {}
    assert grown[-1] == ("assistant", "앞부분과 더 받은 글", "partial")
    assert finished == [("user", "질문", "complete"), ("assistant", "끝까지 받은 답", "complete")]


@pytest.mark.no_model
def test_other_private_names_still_stop_at_the_queue_host_store():
    _connection, store = _stores(True)
    with pytest.raises(AttributeError):
        store._not_a_conversation_helper
