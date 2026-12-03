"""#106 (queue): a finished or stopped search's rows go, and only that owner's."""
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
from pc_search_cursor_store import PcSearchCursorStore, SEARCH_CURSOR_CLEANUP_METHODS  # noqa: E402

MIGRATION = CHAT / "migrations" / "150_pc_search_cursor.sql"
OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
REF = "call_" + "1" * 24
REF2 = "call_" + "2" * 24
CURSOR = "walk_" + "a" * 32


def _run(awaitable):
    return asyncio.run(awaitable)


@pytest.fixture
def store(tmp_path):
    with closing(connect(str(tmp_path / "queue.db"))) as conn:
        conn.executescript(MIGRATION.read_text(encoding="utf-8"))
        yield PcSearchCursorStore(db=SqliteD1(conn))


def _record(store, owner, ref, cursor=CURSOR):
    _run(store.remember_search_call(user_id=owner, tool_call_ref=ref, search_query="보고서",
                                    search_path="", search_mode="name"))
    _run(store.attach_search_cursor(user_id=owner, tool_call_ref=ref, cursor=cursor))


def test_forgetting_a_search_drops_that_owners_rows_only(store):
    _record(store, OWNER, REF)
    _record(store, OTHER, REF2)
    assert _run(store.forget_search(user_id=OWNER, tool_call_ref=REF2, cursor=CURSOR)) is True
    assert _run(store.read_search_cursor(user_id=OWNER, cursor=CURSOR)) is None
    assert _run(store.read_search_cursor(user_id=OTHER, cursor=CURSOR))["search_query"] == "보고서"


def test_forgetting_by_call_ref_alone_drops_that_call(store):
    _record(store, OWNER, REF)
    assert _run(store.forget_search(user_id=OWNER, tool_call_ref=REF)) is True
    assert _run(store.read_search_cursor(user_id=OWNER, cursor=CURSOR)) is None


def test_forgetting_needs_an_owner_and_a_valid_name(store):
    _record(store, OWNER, REF)
    assert _run(store.forget_search(user_id="", tool_call_ref=REF)) is False
    assert _run(store.forget_search(user_id=OWNER)) is False
    assert _run(store.forget_search(user_id=OWNER, cursor="nope")) is False
    assert _run(store.read_search_cursor(user_id=OWNER, cursor=CURSOR)) is not None


def test_stale_rows_go_by_time_for_every_owner(store):
    _record(store, OWNER, REF)
    _record(store, OTHER, REF2, cursor="walk_" + "d" * 32)
    assert _run(store.forget_stale_searches(before="2000-01-01T00:00:00.000Z")) is True
    assert _run(store.read_search_cursor(user_id=OWNER, cursor=CURSOR)) is not None
    assert _run(store.forget_stale_searches(before="2999-01-01T00:00:00.000Z")) is True
    assert _run(store.read_search_cursor(user_id=OWNER, cursor=CURSOR)) is None
    assert _run(store.read_search_cursor(user_id=OTHER, cursor="walk_" + "d" * 32)) is None
    assert _run(store.forget_stale_searches(before="")) is False


def test_the_removal_methods_are_their_own_set():
    assert SEARCH_CURSOR_CLEANUP_METHODS == frozenset({"forget_search", "forget_stale_searches"})
