"""#106 (queue): the search a page cursor belongs to, kept per owner.

A search call is recorded under its owner and tool call ref when it is dispatched; the PC
answer that names next_cursor links that cursor to the record. Reads are owner-scoped: another
owner's cursor, or one never recorded, finds nothing.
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

import schema  # noqa: E402
from app.d1_sqlite import SqliteD1, connect  # noqa: E402
from pc_search_cursor_store import SEARCH_CURSOR_METHODS, PcSearchCursorStore  # noqa: E402

MIGRATION = CHAT / "migrations" / "150_pc_search_cursor.sql"
OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
REF = "call_" + "1" * 24
CURSOR = "walk_" + "a" * 32


def _run(awaitable):
    return asyncio.run(awaitable)


@pytest.fixture
def store(tmp_path):
    with closing(connect(str(tmp_path / "queue.db"))) as conn:
        conn.executescript(MIGRATION.read_text(encoding="utf-8"))
        yield PcSearchCursorStore(db=SqliteD1(conn))


def _record(store, *, owner=OWNER, ref=REF, query="보고서", path="", mode="name"):
    return _run(store.remember_search_call(
        user_id=owner, tool_call_ref=ref, search_query=query, search_path=path, search_mode=mode))


def test_recorded_search_is_found_by_its_cursor_after_the_answer_names_it(store):
    assert _record(store) is True
    assert _run(store.read_search_cursor(user_id=OWNER, cursor=CURSOR)) is None
    assert _run(store.attach_search_cursor(user_id=OWNER, tool_call_ref=REF, cursor=CURSOR)) is True
    assert _run(store.read_search_cursor(user_id=OWNER, cursor=CURSOR)) == {
        "search_query": "보고서", "search_path": "", "search_mode": "name"}


def test_another_owners_cursor_finds_nothing(store):
    _record(store)
    _run(store.attach_search_cursor(user_id=OWNER, tool_call_ref=REF, cursor=CURSOR))
    assert _run(store.read_search_cursor(user_id=OTHER, cursor=CURSOR)) is None


def test_attach_for_another_owner_does_not_touch_the_record(store):
    _record(store)
    _run(store.attach_search_cursor(user_id=OTHER, tool_call_ref=REF, cursor=CURSOR))
    assert _run(store.read_search_cursor(user_id=OWNER, cursor=CURSOR)) is None


def test_an_unknown_cursor_finds_nothing(store):
    _record(store)
    assert _run(store.read_search_cursor(user_id=OWNER, cursor="walk_" + "c" * 32)) is None


def test_recording_the_same_call_twice_keeps_the_first_record(store):
    _record(store, query="첫째")
    _record(store, query="둘째")
    _run(store.attach_search_cursor(user_id=OWNER, tool_call_ref=REF, cursor=CURSOR))
    assert _run(store.read_search_cursor(user_id=OWNER, cursor=CURSOR))["search_query"] == "첫째"


@pytest.mark.parametrize("kwargs", [
    {"search_mode": "both"},
    {"search_query": ""},
    {"search_query": "a\nb"},
    {"search_path": "x" * 2049},
    {"tool_call_ref": "bad ref"},
    {"user_id": ""},
])
def test_invalid_records_are_refused(store, kwargs):
    arguments = {"user_id": OWNER, "tool_call_ref": REF, "search_query": "보고서",
                 "search_path": "", "search_mode": "name", **kwargs}
    assert _run(store.remember_search_call(**arguments)) is False
    assert _run(store.attach_search_cursor(user_id=OWNER, tool_call_ref=REF, cursor=CURSOR)) is True


def test_malformed_cursor_is_refused_on_attach_and_read(store):
    _record(store)
    assert _run(store.attach_search_cursor(user_id=OWNER, tool_call_ref=REF, cursor="nope")) is False
    assert _run(store.read_search_cursor(user_id=OWNER, cursor="nope")) is None


def test_the_store_methods_and_table_are_wired_for_the_queue():
    assert SEARCH_CURSOR_METHODS == frozenset({
        "remember_search_call", "attach_search_cursor", "read_search_cursor"})
    assert "pc_search_cursor" in schema.QUEUE_TABLES
