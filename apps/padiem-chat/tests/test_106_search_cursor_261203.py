"""#106 pc_search: 이어 받기·멈추기는 cursor 만 주면 된다 (처음 검색 조건은 기록에서 찾는다).

- 검사: cursor 만 준 다음 쪽 호출과 멈추기 호출이 검사를 통과하고, 잘못된 cursor 는 거절한다.
- 채우기: 처음 검색의 query·폴더·종류를 cursor 로 찾는다. 남의 cursor, 기록에 없는 cursor,
  종류가 다른 호출, 다른 폴더를 적은 호출은 거절한다.
- 기록: 처음 검색은 호출 때 적히고, PC 답의 next_cursor 로 그 기록과 cursor 가 이어진다.
- 설명: 도구 설명에 cursor 만으로 이어 받기·멈추기가 된다는 말과 pc_delete 의 폴더 휴지통 문장이 있다.
"""
from __future__ import annotations

import json

import pytest

from app.mcp_gateway_transport import _TOOLS, validate_tool_arguments

OWNER = "owner-a"
CURSOR = "walk_" + "a" * 32
UNKNOWN = "walk_" + "b" * 32
REF = "call_" + "1" * 24


class FakeHistory:
    """The two store calls the Chat server makes, kept in memory."""

    def __init__(self):
        self.rows = {}

    async def remember_pc_search_call(self, *, user_id, tool_call_ref, search_query, search_path, search_mode):
        self.rows.setdefault((user_id, tool_call_ref), {
            "search_query": search_query, "search_path": search_path,
            "search_mode": search_mode, "cursor": None,
        })
        return True

    async def attach_pc_search_cursor(self, *, user_id, tool_call_ref, cursor):
        row = self.rows.get((user_id, tool_call_ref))
        if row is not None:
            row["cursor"] = cursor
        return True

    async def read_pc_search_cursor(self, *, user_id, cursor):
        for (owner, _ref), row in self.rows.items():
            if owner == user_id and row["cursor"] == cursor:
                return {key: row[key] for key in ("search_query", "search_path", "search_mode")}
        return None


async def _recorded_history():
    history = FakeHistory()
    await history.remember_pc_search_call(
        user_id=OWNER, tool_call_ref=REF, search_query="보고서", search_path="", search_mode="name")
    await history.attach_pc_search_cursor(user_id=OWNER, tool_call_ref=REF, cursor=CURSOR)
    return history


# ── 검사 ────────────────────────────────────────────────────────────────────


def test_stop_request_with_only_the_cursor_passes_the_argument_check():
    assert validate_tool_arguments("pc_search", {"cursor": CURSOR, "cancel": True}) is True
    assert validate_tool_arguments("pc_search_contents", {"cursor": CURSOR, "cancel": True}) is True


def test_next_page_with_only_the_cursor_passes_the_argument_check():
    assert validate_tool_arguments("pc_search", {"cursor": CURSOR}) is True
    assert validate_tool_arguments("pc_search", {"cursor": CURSOR, "page_size": 20, "path": "."}) is True


def test_malformed_cursor_or_cancel_value_is_still_refused():
    assert validate_tool_arguments("pc_search", {"cursor": "not-a-cursor", "cancel": True}) is False
    assert validate_tool_arguments("pc_search", {"cursor": CURSOR, "cancel": "yes"}) is False
    assert validate_tool_arguments("pc_search", {"cancel": True}) is False


# ── 채우기 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_stored_search_fills_the_next_page_and_keeps_the_mode():
    from app.pc_search_cursor import resolve_search_continuation

    filled = await resolve_search_continuation(
        (await _recorded_history()), uid=OWNER, arguments={"cursor": CURSOR}, tool_name="pc_search")
    assert filled == {"cursor": CURSOR, "query": "보고서", "path": ".", "recursive": True}


@pytest.mark.asyncio
async def test_stop_request_uses_the_stored_search_and_keeps_cancel():
    from app.pc_search_cursor import resolve_search_continuation

    filled = await resolve_search_continuation(
        (await _recorded_history()), uid=OWNER, arguments={"cursor": CURSOR, "cancel": True}, tool_name="pc_search")
    assert filled["cancel"] is True and filled["query"] == "보고서" and filled["recursive"] is True


@pytest.mark.asyncio
async def test_another_owners_cursor_is_refused():
    from app.pc_search_cursor import resolve_search_continuation

    with pytest.raises(ValueError):
        await resolve_search_continuation(
            (await _recorded_history()), uid="owner-b", arguments={"cursor": CURSOR}, tool_name="pc_search")


@pytest.mark.asyncio
async def test_unrecorded_cursor_is_refused():
    from app.pc_search_cursor import resolve_search_continuation

    with pytest.raises(ValueError):
        await resolve_search_continuation(
            (await _recorded_history()), uid=OWNER, arguments={"cursor": UNKNOWN, "cancel": True}, tool_name="pc_search")


@pytest.mark.asyncio
async def test_missing_store_refuses_a_cursor_only_call():
    from app.pc_search_cursor import resolve_search_continuation

    with pytest.raises(ValueError):
        await resolve_search_continuation(
            object(), uid=OWNER, arguments={"cursor": CURSOR}, tool_name="pc_search")


@pytest.mark.asyncio
async def test_search_kind_must_match_the_recorded_mode():
    from app.pc_search_cursor import resolve_search_continuation

    with pytest.raises(ValueError):
        await resolve_search_continuation(
            (await _recorded_history()), uid=OWNER, arguments={"cursor": CURSOR}, tool_name="pc_search_contents")


@pytest.mark.asyncio
async def test_a_different_folder_than_the_recorded_one_is_refused():
    from app.pc_search_cursor import resolve_search_continuation

    with pytest.raises(ValueError):
        await resolve_search_continuation(
            (await _recorded_history()), uid=OWNER, arguments={"cursor": CURSOR, "path": "other"}, tool_name="pc_search")


@pytest.mark.asyncio
async def test_the_recorded_folder_may_be_named_as_the_dot_folder():
    from app.pc_search_cursor import resolve_search_continuation

    filled = await resolve_search_continuation(
        (await _recorded_history()), uid=OWNER, arguments={"cursor": CURSOR, "path": "./"}, tool_name="pc_search")
    assert filled["path"] == "."


# ── 기록 ────────────────────────────────────────────────────────────────────


def test_next_cursor_is_read_from_the_pc_answer_directly_or_inside_output():
    from app.pc_search_cursor import next_cursor_of

    assert next_cursor_of(json.dumps({"next_cursor": CURSOR, "status": "running"})) == CURSOR
    assert next_cursor_of(json.dumps({"output": json.dumps({"search_id": CURSOR})})) == CURSOR
    assert next_cursor_of(json.dumps({"next_cursor": "bad"})) is None
    assert next_cursor_of(json.dumps({"entries": []})) is None
    assert next_cursor_of("not json") is None


@pytest.mark.asyncio
async def test_recording_without_a_store_or_owner_does_nothing():
    from app.pc_search_cursor import attach_search_cursor, remember_search_call

    await remember_search_call(object(), uid=OWNER, tool_call_ref=REF, query="x", path=".", mode="name")
    await attach_search_cursor(object(), uid=OWNER, tool_call_ref=REF, raw=json.dumps({"next_cursor": CURSOR}))
    history = FakeHistory()
    await remember_search_call(history, uid="", tool_call_ref=REF, query="x", path=".", mode="name")
    assert history.rows == {}


# ── 설명 ────────────────────────────────────────────────────────────────────


def test_search_descriptions_say_that_continuing_and_stopping_need_only_the_cursor():
    for name in ("pc_search", "pc_search_contents"):
        assert "이어 받기·멈추기는 cursor(와 cancel)만 주면 됩니다" in _TOOLS[name]["description"], name


def test_delete_description_says_folders_go_to_the_recycle_bin():
    assert "파일이나 폴더를 지웁니다(폴더는 휴지통으로)" in _TOOLS["pc_delete"]["description"]


@pytest.mark.asyncio
async def test_the_real_chat_store_reaches_the_queue_with_the_names_the_helpers_use():
    from app.pc_search_cursor import attach_search_cursor, remember_search_call, resolve_search_continuation
    from app.queue_store_proxy import QueueForwardingHistoryStore

    calls = []

    class Queue:
        async def call(self, method, **arguments):
            calls.append(method)
            if method == "read_search_cursor":
                return {"search_query": "보고서", "search_path": ".", "search_mode": "name"}
            return True

    store = QueueForwardingHistoryStore(object(), Queue())
    await remember_search_call(store, uid=OWNER, tool_call_ref=REF, query="보고서", path=".", mode="name")
    await attach_search_cursor(store, uid=OWNER, tool_call_ref=REF, raw=json.dumps({"next_cursor": CURSOR}))
    filled = await resolve_search_continuation(
        store, uid=OWNER, arguments={"cursor": CURSOR}, tool_name="pc_search")
    assert filled["query"] == "보고서" and filled["recursive"] is True
    assert calls == ["remember_search_call", "attach_search_cursor", "read_search_cursor"]
