"""#106 (queue): a search is also found by its search_id, the id of the whole search.

A walk answer names two ids: next_cursor (new on every page) and search_id (the id the search
started with). A page continues from the first; a stop is given the second. The record answers to
both, owner by owner, and goes away with the search.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
import pathlib
import sys

import pytest

QUEUE = pathlib.Path(__file__).resolve().parents[1]
CHAT = QUEUE.parents[1] / "apps" / "padiem-chat"
for _root in (CHAT, QUEUE):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

from app.d1_sqlite import SqliteD1, connect  # noqa: E402
from pc_search_cursor_store import PcSearchCursorStore  # noqa: E402

MIGRATION = CHAT / "migrations" / "150_pc_search_cursor.sql"
OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
REF = "call_" + "1" * 24
REF2 = "call_" + "2" * 24
NEXT = "walk_" + "a" * 32
NEXT2 = "walk_" + "e" * 32
SEARCH = "walk_" + "c" * 32
KEYED_RUN = "mcp_file_" + "1" * 32


def _run(awaitable):
    return asyncio.run(awaitable)


@pytest.fixture
def db(tmp_path):
    with closing(connect(str(tmp_path / "queue.db"))) as conn:
        conn.executescript(MIGRATION.read_text(encoding="utf-8"))
        yield conn


@pytest.fixture
def store(db):
    return PcSearchCursorStore(db=SqliteD1(db))


def _record(store, *, owner=OWNER, ref=REF, query="보고서", path="G:/a", mode="name"):
    return _run(store.remember_search_call(
        user_id=owner, tool_call_ref=ref, search_query=query, search_path=path, search_mode=mode))


def _attach(store, *, owner=OWNER, ref=REF, cursor=NEXT, search_id=SEARCH):
    return _run(store.attach_search_cursor(user_id=owner, tool_call_ref=ref, cursor=cursor, search_id=search_id))


def _read(store, cursor, owner=OWNER):
    return _run(store.read_search_cursor(user_id=owner, cursor=cursor))


FOUND = {"search_query": "보고서", "search_path": "G:/a", "search_mode": "name"}


def test_the_search_is_found_by_its_next_cursor_and_by_its_search_id(store):
    _record(store)
    assert _attach(store) is True
    assert _read(store, NEXT) == FOUND
    assert _read(store, SEARCH) == FOUND


def test_another_owners_search_id_finds_nothing(store):
    _record(store)
    _attach(store)
    assert _read(store, SEARCH, owner=OTHER) is None


def test_a_later_page_of_the_same_search_keeps_answering_to_the_search_id(store):
    _record(store)
    _attach(store)
    _record(store, ref=REF2)
    _attach(store, ref=REF2, cursor=NEXT2)
    assert _read(store, NEXT) == FOUND and _read(store, NEXT2) == FOUND and _read(store, SEARCH) == FOUND


def test_a_search_id_equal_to_the_cursor_or_missing_adds_no_second_record(store, db):
    _record(store)
    _attach(store, search_id=NEXT)
    _attach(store, search_id=None)
    assert db.execute("SELECT COUNT(*) FROM pc_search_cursor").fetchone()[0] == 1


def test_a_search_id_of_an_unrecorded_call_records_nothing(store, db):
    assert _attach(store) is True
    assert db.execute("SELECT COUNT(*) FROM pc_search_cursor").fetchone()[0] == 0
    assert _read(store, SEARCH) is None


def test_a_malformed_search_id_is_refused_and_changes_nothing(store):
    _record(store)
    assert _attach(store, search_id="nope") is False
    assert _read(store, NEXT) is None


def test_forgetting_the_call_drops_its_search_id_record_too(store, db):
    _record(store)
    _attach(store)
    assert _run(store.forget_search(user_id=OWNER, tool_call_ref=REF)) is True
    assert db.execute("SELECT COUNT(*) FROM pc_search_cursor").fetchone()[0] == 0


def test_forgetting_by_the_search_id_drops_that_owners_records_of_the_search_only(store):
    _record(store)
    _attach(store)
    _record(store, owner=OTHER)
    _attach(store, owner=OTHER)
    assert _run(store.forget_search(user_id=OWNER, cursor=SEARCH)) is True
    assert _read(store, SEARCH) is None
    assert _read(store, SEARCH, owner=OTHER) == FOUND


# ── Chat helpers over the real queue store ─────────────────────────────────


class _Host:
    """The Chat server's store calls, answered by the real queue store."""

    def __init__(self, store):
        self.store = store

    async def remember_search_call(self, **arguments):
        return await self.store.remember_search_call(**arguments)

    async def attach_search_cursor(self, **arguments):
        return await self.store.attach_search_cursor(**arguments)

    async def forget_search(self, **arguments):
        return await self.store.forget_search(**arguments)

    async def read_pc_search_cursor(self, **arguments):
        return await self.store.read_search_cursor(**arguments)


def _page(more=True):
    import json

    return json.dumps({"output": json.dumps({
        "ok": True, "status": "running" if more else "completed", "has_more": more,
        "continuation_allowed": more, "next_cursor": NEXT if more else None, "search_id": SEARCH})})


@pytest.mark.parametrize("record_ref", [REF, KEYED_RUN])
def test_a_page_and_a_stop_by_search_id_resolve_from_the_real_store(store, record_ref):
    from app.pc_search_cursor import attach_search_cursor, remember_search_call, resolve_search_continuation

    host = _Host(store)

    async def scenario():
        await remember_search_call(host, uid=OWNER, tool_call_ref=record_ref, query="보고서", path=".", mode="name")
        await attach_search_cursor(host, uid=OWNER, tool_call_ref=record_ref, raw=_page())
        page = await resolve_search_continuation(
            host, uid=OWNER, arguments={"cursor": NEXT}, tool_name="pc_search")
        stop = await resolve_search_continuation(
            host, uid=OWNER, arguments={"cursor": SEARCH, "cancel": True}, tool_name="pc_search")
        return page, stop

    page, stop = _run(scenario())
    assert page == {"cursor": NEXT, "query": "보고서", "path": ".", "recursive": True}
    assert stop == {"cursor": SEARCH, "cancel": True, "query": "보고서", "path": ".", "recursive": True}
    # The stop dropped the records that answer to the search id: the same stop is now unknown.
    with pytest.raises(ValueError):
        _run(resolve_search_continuation(
            host, uid=OWNER, arguments={"cursor": SEARCH, "cancel": True}, tool_name="pc_search"))


def test_the_last_page_leaves_no_record_of_the_search(store, db):
    from app.pc_search_cursor import attach_search_cursor, remember_search_call

    host = _Host(store)

    async def scenario():
        await remember_search_call(host, uid=OWNER, tool_call_ref=REF, query="보고서", path=".", mode="name")
        await attach_search_cursor(host, uid=OWNER, tool_call_ref=REF, raw=_page())
        await attach_search_cursor(host, uid=OWNER, tool_call_ref=REF, raw=_page(more=False))

    _run(scenario())
    assert db.execute("SELECT COUNT(*) FROM pc_search_cursor").fetchone()[0] == 0
