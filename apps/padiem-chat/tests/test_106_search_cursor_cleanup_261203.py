"""#106 pc_search: a search that is over leaves no cursor record, and an older queue changes nothing.

- 끝: 마지막 쪽(이어 갈 수 없는 답)과 멈추기가 그 검색의 줄을 지운다. 지우기 실패는 응답을 실패로 만들지 않는다.
- 옛 큐: 이 메서드들을 400 으로 거절하는 큐에서도 cursor 없는 처음 검색은 그대로 성공하고,
  cursor 만 준 호출은 새 오류 모양 없이 같은 거절로 돌아간다.
- 정리: 하루 한 번 도는 커넥터 정리가 호출 기록 기간이 정해졌을 때 끝나지 않은 검색의 줄도 지운다.
"""
from __future__ import annotations

import json

import pytest

from app.pc_search_cursor import attach_search_cursor, remember_search_call, resolve_search_continuation
from app.queue_store_proxy import QueueForwardingHistoryStore, QueueUnavailable

OWNER = "owner-a"
OTHER = "owner-b"
CURSOR = "walk_" + "a" * 32
SEARCH_ID = "walk_" + "c" * 32
REF = "call_" + "1" * 24
REF2 = "call_" + "2" * 24


class FakeHistory:
    """The store calls the Chat server makes, kept in memory; removal is owner-scoped like the queue's."""

    def __init__(self, *, fail_forget=False):
        self.rows = {}
        self.fail_forget = fail_forget

    async def remember_search_call(self, *, user_id, tool_call_ref, search_query, search_path, search_mode):
        self.rows.setdefault((user_id, tool_call_ref), {"search_query": search_query, "search_path": search_path,
                                                       "search_mode": search_mode, "cursor": None})
        return True

    async def attach_search_cursor(self, *, user_id, tool_call_ref, cursor):
        self.rows[(user_id, tool_call_ref)]["cursor"] = cursor
        return True

    async def read_pc_search_cursor(self, *, user_id, cursor):
        for (owner, _ref), row in self.rows.items():
            if owner == user_id and row["cursor"] == cursor:
                return {key: row[key] for key in ("search_query", "search_path", "search_mode")}
        return None

    async def forget_search(self, *, user_id, tool_call_ref=None, cursor=None):
        if self.fail_forget:
            raise QueueUnavailable("refused", status_code=500)
        for key in [key for key, row in self.rows.items()
                    if key[0] == user_id and (key[1] == tool_call_ref or row["cursor"] == cursor)]:
            del self.rows[key]
        return True


async def _two_searches(history):
    for owner, ref, cursor in ((OWNER, REF, CURSOR), (OTHER, REF2, CURSOR)):
        await remember_search_call(history, uid=owner, tool_call_ref=ref, query="보고서", path=".", mode="name")
        await attach_search_cursor(history, uid=owner, tool_call_ref=ref, raw=json.dumps({"next_cursor": cursor}))


def _last_page(search_id=CURSOR):
    return json.dumps({"output": json.dumps({
        "status": "complete", "has_more": False, "continuation_allowed": False, "search_id": search_id})})


@pytest.mark.asyncio
async def test_the_last_page_drops_the_records_of_that_owner_only():
    history = FakeHistory()
    await _two_searches(history)
    await remember_search_call(history, uid=OWNER, tool_call_ref=REF2, query="보고서", path=".", mode="name")
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=REF2, raw=_last_page())
    assert (OWNER, REF) not in history.rows and (OWNER, REF2) not in history.rows
    assert (OTHER, REF2) in history.rows


@pytest.mark.asyncio
async def test_a_stop_drops_the_record_of_that_owner_only():
    history = FakeHistory()
    await _two_searches(history)
    await resolve_search_continuation(
        history, uid=OWNER, arguments={"cursor": CURSOR, "cancel": True}, tool_name="pc_search")
    assert (OWNER, REF) not in history.rows
    assert (OTHER, REF2) in history.rows


@pytest.mark.asyncio
async def test_a_next_page_keeps_the_record_and_a_next_cursor_answer_is_not_an_end():
    history = FakeHistory()
    await _two_searches(history)
    await resolve_search_continuation(history, uid=OWNER, arguments={"cursor": CURSOR}, tool_name="pc_search")
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=REF, raw=json.dumps(
        {"has_more": True, "continuation_allowed": True, "next_cursor": CURSOR, "search_id": SEARCH_ID}))
    assert (OWNER, REF) in history.rows


@pytest.mark.asyncio
async def test_a_failed_removal_never_fails_the_stop_or_the_answer():
    history = FakeHistory()
    await _two_searches(history)
    history.fail_forget = True
    filled = await resolve_search_continuation(
        history, uid=OWNER, arguments={"cursor": CURSOR, "cancel": True}, tool_name="pc_search")
    assert filled["query"] == "보고서"
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=REF, raw=_last_page())


class OldQueue:
    """A queue from before this change: it refuses the cursor methods with a 400."""

    def __init__(self):
        self.calls = []

    async def call(self, method, **arguments):
        self.calls.append(method)
        raise QueueUnavailable("the queue refused the call", status_code=400)


@pytest.mark.asyncio
async def test_an_older_queue_still_lets_a_first_search_through():
    queue = OldQueue()
    store = QueueForwardingHistoryStore(object(), queue)
    await remember_search_call(store, uid=OWNER, tool_call_ref=REF, query="보고서", path=".", mode="name")
    await attach_search_cursor(store, uid=OWNER, tool_call_ref=REF, raw=json.dumps({"next_cursor": CURSOR}))
    await attach_search_cursor(store, uid=OWNER, tool_call_ref=REF, raw=_last_page())
    assert queue.calls == ["remember_search_call", "attach_search_cursor", "forget_search"]


@pytest.mark.asyncio
async def test_an_older_queue_refuses_a_cursor_only_call_like_before():
    store = QueueForwardingHistoryStore(object(), OldQueue())
    for arguments in ({"cursor": CURSOR}, {"cursor": CURSOR, "cancel": True}):
        with pytest.raises(ValueError, match="Invalid MCP PC arguments"):
            await resolve_search_continuation(store, uid=OWNER, arguments=arguments, tool_name="pc_search")


def test_the_daily_connector_run_also_drops_stale_search_records(monkeypatch, tmp_path):
    import asyncio
    from app import connector_retention, local_cpython

    calls = []

    class Client:
        async def call(self, method, **arguments):
            calls.append((method, arguments))

    async def purged(connection, **arguments):
        return {}

    monkeypatch.setattr(local_cpython, "local_data_dir", lambda: tmp_path)
    monkeypatch.setattr(connector_retention, "purge_under_lock", purged)
    monkeypatch.setattr(connector_retention, "_host_in_flight_reader", lambda binding: (None, Client()))
    periods = connector_retention.Periods(call_records=2)
    asyncio.run(connector_retention._run_once_async(periods, dry_run=False))
    asyncio.run(connector_retention._run_once_async(periods, dry_run=True))
    asyncio.run(connector_retention._run_once_async(connector_retention.Periods(conversations=2), dry_run=False))
    assert [method for method, _ in calls] == ["forget_stale_searches"]
    assert calls[0][1]["before"].endswith("Z")


def test_an_account_deletion_drops_that_accounts_search_records_only():
    import asyncio

    from _support.account_deletion import seed_db
    from app.pc_device_pairing_store import D1PcPairingStore

    db, accounts = seed_db()
    insert = ("INSERT INTO pc_search_cursor(user_id, tool_call_ref, search_query, search_path, search_mode, "
              "cursor, stored_at) VALUES (?,?,?,?,?,?,?)")
    for owner, ref in ((accounts["deleter"], REF), (accounts["other"], REF2)):
        db.conn.execute(insert, (owner, ref, "보고서", ".", "name", CURSOR, "2026-12-03T00:00:00.000Z"))
    assert asyncio.run(D1PcPairingStore(db).delete_account_pc_data(user_id=accounts["deleter"])) is True
    owners = {row[0] for row in db.conn.execute("SELECT user_id FROM pc_search_cursor")}
    assert accounts["deleter"] not in owners and accounts["other"] in owners
