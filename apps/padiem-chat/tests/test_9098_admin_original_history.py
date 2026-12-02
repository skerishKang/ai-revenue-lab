"""#9098: the conversation original of a bounded result, per grade.

A verified admin's result is stored whole in the message row (the bound is
`None`). A member keeps the bounded preview and the private original beside it,
so the whole text can be read back. A failed or unreadable grade is the member
row. The four writers are the command result, the terminal, the local result
and the step result; each is driven through the real store over SQLite.
"""
from __future__ import annotations

import asyncio

import pytest

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS as PC_ADMIN_LIMITS, MEMBER_LIMITS as PC_MEMBER_LIMITS
from app.history import D1HistoryStore, HISTORY_PREVIEW_SUFFIX, HistoryContextIncomplete, HistoryError, MAX_HISTORY_MESSAGE_CHARS
from app.history_store_core import _original_key_message_id
from _support.multi_tool_result_storage import (
    CONVERSATION, OWNER, RUN, _DB, _PrivateR2, _command_message_id, _database, _messages,
    _stage_command, _stage_run,
)


class _RemovingR2(_PrivateR2):
    """The private bucket double, recording puts and the delete an unlanded original gets."""

    def __init__(self) -> None:
        super().__init__()
        self.put_keys: list[str] = []
        self.deleted: list[str] = []

    async def put(self, key: str, payload, **kwargs) -> None:
        self.put_keys.append(key)
        await super().put(key, payload, **kwargs)

    async def delete(self, key: str) -> None:
        self.deleted.append(key)
        self.objects.pop(key, None)


def _big(n: int) -> str:
    # Korean text without edge whitespace, so the default edge trim is a no-op.
    return "".join("가" if i % 2 else "나" for i in range(n))


def _store(connection, grade: str) -> tuple[D1HistoryStore, _RemovingR2]:
    bucket = _RemovingR2()
    store = D1HistoryStore(_DB(connection), full_context_bucket=bucket)
    if grade == "admin":
        async def resolve(_user_id):
            return PC_ADMIN_LIMITS
    elif grade == "member":
        async def resolve(_user_id):
            return PC_MEMBER_LIMITS
    else:
        async def resolve(_user_id):
            raise RuntimeError("authority unavailable")
    store._verified_pc_limits_for_owner = resolve
    return store, bucket


COMMAND_MID = _command_message_id("oracle_mesh_cmd_list", "oracle_mesh_rev_list")
WRITERS = ("command", "terminal", "local", "step")


def _write(store, writer: str, content: str, *, preserve_edges: bool = False) -> bool:
    if writer == "command":
        return asyncio.run(store.append_local_task_result(
            user_id=OWNER, run_id=RUN, message_id=COMMAND_MID, summary="exited/0",
            content=content, status="completed", preserve_edges=preserve_edges,
            command_scope="oracle_mesh_cmd_list",
        ))
    if writer == "terminal":
        return asyncio.run(store.seal_run_terminal(
            user_id=OWNER, run_id=RUN, message_id=RUN + "_final", summary="completed",
            content=content, status="completed",
        ))
    if writer == "local":
        return asyncio.run(store.append_local_task_result(
            user_id=OWNER, run_id=RUN, message_id=RUN + "_answer", summary="exited/0",
            content=content, status="completed", preserve_edges=preserve_edges,
        ))
    return asyncio.run(store.append_step_result_message(
        user_id=OWNER, run_id=RUN, message_id=RUN + "_result", content=content,
    ))


def _mid(writer: str) -> str:
    return {"command": COMMAND_MID, "terminal": RUN + "_final",
            "local": RUN + "_answer", "step": RUN + "_result"}[writer]


def _staged(writer: str):
    connection = _database()
    _stage_run(connection)
    return connection


def _row(connection, writer: str) -> dict:
    return next(row for row in _messages(connection) if row["id"] == _mid(writer))


@pytest.mark.parametrize("writer", WRITERS)
def test_an_admin_result_is_stored_whole_and_reads_back_exact(writer: str) -> None:
    text = _big(MAX_HISTORY_MESSAGE_CHARS + 4_000)
    connection = _staged(writer)
    store, bucket = _store(connection, "admin")
    if writer == "command":
        _stage_command(store, "list")
    assert _write(store, writer, text) is True
    row = _row(connection, writer)
    assert row["content"] == text
    assert not row["content"].endswith(HISTORY_PREVIEW_SUFFIX)
    assert bucket.put_keys == []  # no preview, so no private original is needed


@pytest.mark.parametrize("grade", ("member", "failed"))
@pytest.mark.parametrize("writer", WRITERS)
def test_a_member_or_unreadable_grade_keeps_the_preview_and_the_original(writer: str, grade: str) -> None:
    text = _big(MAX_HISTORY_MESSAGE_CHARS + 4_000)
    connection = _staged(writer)
    store, bucket = _store(connection, grade)
    if writer == "command":
        _stage_command(store, "list")
    assert _write(store, writer, text) is True
    row = _row(connection, writer)
    assert len(row["content"]) == MAX_HISTORY_MESSAGE_CHARS
    assert row["content"].endswith(HISTORY_PREVIEW_SUFFIX)
    assert len(bucket.objects) == 1
    # The whole text comes back through the same reader the run answer uses.
    full = asyncio.run(store._read_full_message(CONVERSATION, {"id": _mid(writer), "content": row["content"]}))
    assert full == text


@pytest.mark.parametrize("writer", WRITERS)
def test_a_member_result_without_a_private_store_is_kept_as_its_preview(writer: str) -> None:
    # No private original store is attached: the PC result is stored as its bounded
    # preview (not an error), and a reader sees that the original is missing.
    text = _big(MAX_HISTORY_MESSAGE_CHARS + 1)
    connection = _staged(writer)
    store, bucket = _store(connection, "member")
    store.full_context_bucket = None
    if writer == "command":
        _stage_command(store, "list")
    assert _write(store, writer, text) is True
    row = _row(connection, writer)
    assert len(row["content"]) == MAX_HISTORY_MESSAGE_CHARS
    assert row["content"].endswith(HISTORY_PREVIEW_SUFFIX)
    assert bucket.put_keys == []
    with pytest.raises(HistoryContextIncomplete):
        asyncio.run(store._read_full_message(CONVERSATION, {"id": _mid(writer), "content": row["content"]}))


@pytest.mark.parametrize("writer", WRITERS)
def test_an_unlanded_original_is_removed_when_the_row_write_fails(writer: str, monkeypatch) -> None:
    text = _big(MAX_HISTORY_MESSAGE_CHARS + 1)
    connection = _staged(writer)
    store, bucket = _store(connection, "member")
    if writer == "command":
        _stage_command(store, "list")

    async def broken_batch(_statements):
        raise RuntimeError("write interrupted")

    monkeypatch.setattr(store.db, "batch", broken_batch)
    with pytest.raises(RuntimeError):
        _write(store, writer, text)
    assert len(bucket.deleted) == 1
    assert bucket.objects == {}


def test_a_member_resend_of_the_same_command_result_is_inert() -> None:
    text = _big(MAX_HISTORY_MESSAGE_CHARS + 500)
    connection = _staged("command")
    store, bucket = _store(connection, "member")
    _stage_command(store, "list")
    assert _write(store, "command", text) is True
    assert _write(store, "command", text) is False
    assert len(bucket.put_keys) == 1  # the resend never stages a second original


def test_edge_whitespace_of_a_terminal_command_result_reads_back_exact() -> None:
    text = "  " + _big(MAX_HISTORY_MESSAGE_CHARS + 900) + "\n\n"
    connection = _staged("command")
    store, _bucket = _store(connection, "member")
    _stage_command(store, "list")
    assert _write(store, "command", text, preserve_edges=True) is True
    row = _row(connection, "command")
    full = asyncio.run(store._read_full_message(CONVERSATION, {"id": COMMAND_MID, "content": row["content"]}))
    assert full == text


def test_a_run_scoped_id_maps_to_a_canonical_original_key_and_strict_keys_stay_strict() -> None:
    mapped = _original_key_message_id(RUN + "_final")
    assert mapped.startswith("msg_ltr_") and len(mapped) == len("msg_ltr_") + 40
    assert _original_key_message_id(COMMAND_MID) == COMMAND_MID
    assert _original_key_message_id(RUN + "_final") == mapped  # deterministic
    # The conversation writer keeps its strict key check.
    with pytest.raises(HistoryError):
        D1HistoryStore._context_key(CONVERSATION, RUN + "_final")
