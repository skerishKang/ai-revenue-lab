"""A permanently deleted conversation leaves no text in the rows kept after it.

Real migrated SQLite schema, the real history store and the real purge passes.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.conversation_purge import purge_deleted_conversations, purge_empty_conversations
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.history_constants import CONNECTOR_RUN_TITLE_PREFIX
from app.project_file_purge import purge_expired_trashed_projects
from _support.migrated_db_template import migrated_connection

OWNER, OTHER = "usr_" + "a" * 32, "usr_" + "b" * 32
SECRET = "비밀 계약 이야기"
LONG_AGO = "2026-01-01T00:00:00.000Z"
KEPT = ("run_id", "channel", "action", "status", "created_at", "conversation_id", "workspace_id",
        "artifact_document_id")


@pytest.fixture
def db(tmp_path):
    connection = migrated_connection(tmp_path / "chat.sqlite3", row_factory=sqlite3.Row)
    try:
        for user_id in (OWNER, OTHER):
            connection.execute(
                "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
                "VALUES (?, 'google', ?, ?, ?, ?)",
                (user_id, "s-" + user_id[-1], f"{user_id[-1]}@example.test", LONG_AGO, LONG_AGO))
        yield connection
    finally:
        connection.close()


class Bucket:
    def put(self, *_args, **_kwargs):
        return None

    def delete(self, _key):
        return None


@pytest.fixture
def history(db):
    return D1HistoryStore(SqliteD1(db), full_context_bucket=Bucket())


def run_row(db, run_id):
    return dict(db.execute("SELECT * FROM claw_run_history WHERE run_id=?", (run_id,)).fetchone())


def texts(db):
    """Every value that may hold the member's words, outside live conversations."""
    out = []
    for table in ("claw_run_history", "claw_approval_handoff", "orchestration_continuations",
                  "claw_conversation_artifact_index"):
        for row in db.execute(f"SELECT * FROM {table}"):
            out += [f"{table}.{key}" for key in row.keys() if SECRET in str(row[key])]
    return out


async def conversation(history, db, *, user_id=OWNER, tag="1", text=SECRET, project_id=None):
    """A conversation with a linked run, an unlinked Chat run and every other copy."""
    cid = await history.append_exchange(
        user_id, None, text + " 질문", text + " 답변", project_id=project_id,
        product_scope=PRODUCT_SCOPE_CHAT)
    await history.record_claw_run(
        user_id, "run_linked_" + tag, "web", "general", "Claw: " + text + " 질문", "completed",
        result_summary=text + " 답변", artifact_document_id="doc_" + tag,
        artifact_filename=text + ".docx", artifact_media_type="application/pdf",
        conversation_id=cid, workspace_id="ws1")
    await history.record_claw_run(
        user_id, "run_chat_" + tag, "web", "general", "Chat: " + text + " 질문", "completed",
        result_summary=text + " 답변")
    await history.record_claw_approval_handoff(
        user_id, "run_linked_" + tag, "cont_" + tag, "pause_" + tag,
        (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        {"app_id": "claw", "session_id": "s", "messages": [{"role": "user", "content": text}]},
        workspace_id="ws1", conversation_id=cid, p01_run_id="p01")
    db.execute(
        "INSERT INTO orchestration_continuations VALUES (?,?,?,?,?,?,?,'active',?,?)",
        ("oc_" + tag, user_id, "op_" + tag, '{"q":"' + text + '"}', text, cid, "2099-01-01T00:00:00+00:00",
         LONG_AGO, LONG_AGO))
    db.execute(
        "INSERT INTO claw_conversation_artifact_index (artifact_id,user_id,conversation_id,workspace_ref,"
        "source_run_ref,filename,media_type,size_bytes,integrity_ref,location_kind,location_ref,created_at) "
        "VALUES (?,?,?,'ws1',?,?,'application/pdf',1,?,'drive','ref',?)",
        ("art_" + tag, user_id, cid, "run_linked_" + tag, text + ".pdf", "0" * 64, LONG_AGO))
    return cid


async def member_delete(history, db, cid):
    assert await history.trash_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    marked = await history.mark_conversation_purging(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    return await history.purge_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT, marked_at=marked)


async def timer_delete(history, db, cid):
    db.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (LONG_AGO, cid))
    return (await purge_deleted_conversations(SqliteD1(db)))["conversations"] == 1


async def make_project(history, db):
    project = await history.create_project(OWNER, "일", "")
    return project.id if hasattr(project, "id") else project["id"]


def snapshot(db, *run_ids):
    return [run_row(db, run_id) for run_id in run_ids]


def assert_cleared(db, tag="1"):
    assert texts(db) == []
    # A run that names its conversation stays marked until the PC queue let go too.
    for run_id, title in (("run_linked_" + tag, " "), ("run_chat_" + tag, "")):
        row = run_row(db, run_id)
        assert (row["title"], row["result_summary"], row["artifact_filename"]) == (title, None, None)
    row = run_row(db, "run_linked_" + tag)
    assert row["status"] == "completed" and row["artifact_document_id"] == "doc_" + tag
    assert row["conversation_id"] and row["workspace_id"] == "ws1"


@pytest.mark.parametrize("delete", [member_delete, timer_delete])
async def test_permanent_delete_clears_every_copy_of_the_text(history, db, delete):
    cid = await conversation(history, db)
    before = {key: run_row(db, "run_linked_1")[key] for key in KEPT}
    assert await delete(history, db, cid)
    assert_cleared(db)
    assert {key: run_row(db, "run_linked_1")[key] for key in KEPT} == before
    assert db.execute("SELECT state FROM orchestration_continuations").fetchone()[0] == "cancelled"
    # The open approval stays as a row, and can no longer be used.
    assert db.execute("SELECT COUNT(*) FROM claw_approval_handoff").fetchone()[0] == 1
    assert await history.load_claw_approval_handoff(OWNER, "run_linked_1", "ws1") is None
    # A finished run without text is not a card in the list, and still a run.
    assert await history.list_recent_claw_runs(OWNER) == []
    assert (await history.get_claw_run(OWNER, "run_linked_1"))["status"] == "completed"


async def test_project_delete_clears_every_conversation_in_it(history, db):
    project_id = await make_project(history, db)
    await conversation(history, db, project_id=project_id)
    await history.append_exchange(OWNER, None, "x", "y", project_id=project_id, product_scope=PRODUCT_SCOPE_CHAT)
    assert await history.delete_project_conversations(OWNER, project_id) == 2
    assert_cleared(db)


async def test_expired_project_clears_every_conversation_in_it(history, db):
    project_id = await make_project(history, db)
    await conversation(history, db, project_id=project_id)
    db.execute("UPDATE projects SET deleted_at=? WHERE id=?", (LONG_AGO, project_id))
    counts = await purge_expired_trashed_projects(SqliteD1(db))
    assert (counts["projects"], counts["conversations"]) == (1, 1)
    assert_cleared(db)


async def test_timer_clears_several_conversations_in_one_pass(history, db):
    for tag in ("1", "2", "3"):
        cid = await conversation(history, db, tag=tag, text=f"{SECRET} {tag}")
        db.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (LONG_AGO, cid))
    assert (await purge_deleted_conversations(SqliteD1(db)))["conversations"] == 3
    for tag in ("1", "2", "3"):
        assert_cleared(db, tag)


async def test_empty_conversation_purge_clears_its_run(history, db):
    cid = await conversation(history, db)
    db.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
    db.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (LONG_AGO, cid))
    assert (await purge_empty_conversations(SqliteD1(db)))["conversations"] == 1
    assert run_row(db, "run_linked_1")["title"] == " "


async def test_trash_keeps_the_text_and_restore_shows_it_again(history, db):
    cid = await conversation(history, db)
    before, listed = snapshot(db, "run_linked_1", "run_chat_1"), await history.list_recent_claw_runs(OWNER)
    everywhere = texts(db)
    assert await history.trash_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert (await purge_deleted_conversations(SqliteD1(db)))["conversations"] == 0
    assert texts(db) == everywhere
    assert await history.restore_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert snapshot(db, "run_linked_1", "run_chat_1") == before
    assert await history.list_recent_claw_runs(OWNER) == listed


async def test_other_conversations_and_other_members_are_untouched(history, db):
    cid = await conversation(history, db)
    # The same words at the same time, in another conversation and by another member.
    await conversation(history, db, tag="2")
    await conversation(history, db, tag="3", user_id=OTHER)
    # A run of a turn that was never saved in a conversation.
    await history.record_claw_run(OWNER, "run_unsaved", "web", "general", "Chat: " + SECRET + " 질문",
                                  "completed", result_summary="전혀 다른 답")
    # A row left by a conversation that was deleted for good before.
    await history.record_claw_run(OWNER, "run_past", "web", "general", "Claw: " + SECRET, "completed",
                                  result_summary=SECRET, conversation_id="chat_" + "9" * 32)
    others = ("run_linked_2", "run_chat_2", "run_linked_3", "run_chat_3", "run_unsaved", "run_past")
    before = snapshot(db, *others)
    assert await member_delete(history, db, cid)
    assert snapshot(db, *others) == before
    assert run_row(db, "run_linked_1")["title"] == " "
    # Two of the owner's conversations hold the same turn, so its Chat runs wait
    # for the second one.
    assert run_row(db, "run_chat_1")["title"] != ""
    second = run_row(db, "run_linked_2")["conversation_id"]
    assert await member_delete(history, db, second)
    assert run_row(db, "run_chat_1")["title"] == run_row(db, "run_chat_2")["title"] == ""
    assert snapshot(db, "run_linked_3", "run_chat_3", "run_unsaved", "run_past") == before[2:]


@pytest.mark.parametrize("path", ["member", "timer", "project"])
async def test_a_failed_batch_changes_nothing_and_the_retry_clears(history, db, path):
    project_id = await make_project(history, db) if path == "project" else None
    cid = await conversation(history, db, project_id=project_id)
    before = snapshot(db, "run_linked_1", "run_chat_1")
    everywhere = texts(db)
    db.execute("CREATE TRIGGER stop_it BEFORE DELETE ON claw_conversation_artifact_index "
               "BEGIN SELECT RAISE(ABORT, 'disk'); END")
    if path == "project":
        db.execute("UPDATE projects SET deleted_at=? WHERE id=?", (LONG_AGO, project_id))
        with pytest.raises(Exception):
            await purge_expired_trashed_projects(SqliteD1(db))
        db.execute("UPDATE projects SET purging_at=?", (LONG_AGO,))
    elif path == "member":
        assert await member_delete(history, db, cid) is False
        await history.unmark_conversation_purging(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    else:
        with pytest.raises(Exception):
            await timer_delete(history, db, cid)
    assert snapshot(db, "run_linked_1", "run_chat_1") == before and texts(db) == everywhere
    assert db.execute("SELECT COUNT(*) FROM messages WHERE conversation_id=?", (cid,)).fetchone()[0] == 2
    db.execute("DROP TRIGGER stop_it")
    if path == "project":
        assert (await purge_expired_trashed_projects(SqliteD1(db)))["projects"] == 1
    else:
        assert await (member_delete if path == "member" else timer_delete)(history, db, cid)
    assert_cleared(db)


async def test_a_run_still_working_ends_without_storing_text_again(history, db):
    cid = await conversation(history, db)
    for run_id, title in (("run_a", "PC: " + SECRET), ("run_b", "PC: " + SECRET), ("run_c", "PC: " + SECRET),
                          ("run_d", CONNECTOR_RUN_TITLE_PREFIX + SECRET)):
        await history.record_claw_run(OWNER, run_id, "web", "pc_files_query", title, "running",
                                      result_summary=None, conversation_id=cid, workspace_id="ws1")
    assert await member_delete(history, db, cid)
    # Work still going on stays in the list, so it can be followed.
    assert {row["run_id"] for row in await history.list_recent_claw_runs(OWNER)} == {
        "run_a", "run_b", "run_c", "run_d"}
    assert await history.update_claw_run_status(
        OWNER, "run_a", "completed", result_summary=SECRET, artifact_document_id="doc_9",
        artifact_filename=SECRET + ".docx")
    await history.record_claw_run(OWNER, "run_b", "web", "pc_files_query", "PC: " + SECRET, "failed",
                                  result_summary=SECRET, artifact_filename=SECRET, conversation_id=cid)
    assert not await history.append_local_task_result(
        user_id=OWNER, run_id="run_c", message_id="m1", summary=SECRET, content=SECRET, status="completed")
    await history.seal_connector_run(
        user_id=OWNER, run_id="run_d", summary=SECRET, status="completed")
    assert [run_row(db, run)["status"] for run in ("run_a", "run_b", "run_c", "run_d")] == [
        "completed", "failed", "completed", "completed"]
    assert texts(db) == []
    assert run_row(db, "run_d")["title"] == CONNECTOR_RUN_TITLE_PREFIX + " "
    assert await history.list_recent_claw_runs(OWNER) == []
