"""A conversation deleted for good leaves nothing of its PC work in the queue service.

These cases drive the real queue service: its door, its database and its files.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from _queue_store_support import _app, _body, _call, _handler, _Request
from app import connector_retention
from app.d1_sqlite import SqliteD1
from app.purged_conversation_pc_records import clear_purged_pc_records
from app.queue_store_proxy import QueueUnavailable

OWNER, OTHER = "account-one", "account-two"
SECRET = "secret-plan"
PAST, LATER = "2026-01-01T00:00:00.000Z", "2099-12-24T00:00:00.000Z"
CALL = {"method": "forget_run_records", "arguments": {"user_id": OWNER, "run_ids": ["run-1"]}}


def dispatch(app, number, run, *, who=OWNER, state="done", expires=PAST, claimed=None, op=None, text=None):
    """One command with everything the queue may keep beside it."""
    db, job = app.state.queue_database.connection, "dsp_" + format(number, "032x")
    text = text or f"{SECRET}-{who}-{run}"
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, tool_request_ref, "
        "tool_call_ref, request_id, revision_ref, evidence_ref, request_fingerprint, account_ref, "
        "workspace_ref, device_id, binding_ref, node_ref, root_ref, path_relative, file_path, kind, "
        "command_text, state, expires_at, created_at, read_only, nonce_sha256, claimed_until) "
        "VALUES (" + ",".join("?" * 26) + ")",
        (job, who, run, "cmd", f"tool-{number}", f"tool-{number}", "req", "rev", text, "f" * 64, who, who,
         "device", who, "node", "root", text, "C:/" + text, "command", text, state, expires, PAST, 1,
         format(number, "064x") if claimed else None, claimed))
    db.execute("INSERT INTO queue_background_dispatch (dispatch_id, background, job_operation_json) "
               "VALUES (?,1,?)", (job, json.dumps(op or {"op": "read", "path": "C:/" + text})))
    db.execute("INSERT INTO oracle_mesh_page_result VALUES (?,?,?)",
               (job, base64.b64encode(text.encode()).decode(), PAST))
    db.execute(
        "INSERT INTO oracle_mesh_result_attempts (dispatch_id, nonce_sha256, user_id, run_id, command_id, "
        "revision_ref, account_ref, workspace_ref, device_id, node_ref, root_ref, kind, command_text) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (job, format(number + 900, "064x"), who, run, "cmd", "rev", who, who, "device", "node", "root",
         "command", text))
    for ref in (f"tool-{number}", f"tool-{number}#id"):
        db.execute("INSERT INTO pc_search_cursor VALUES (?,?,?,?,?,?,?)",
                   (who, ref, text, "C:/" + text, "name", None, PAST))
    return job


def receipt(tmp_path, job, *, who=OWNER, state="done", delivered=True, text=SECRET):
    owner = json.dumps([who, "subject", "session"])
    base = tmp_path / "jobs" / hashlib.sha256(json.dumps([owner, job]).encode()).hexdigest()
    base.parent.mkdir(exist_ok=True)
    base.with_suffix(".log").write_text(text)
    base.with_suffix(".json").write_text(json.dumps(
        {"job_id": job, "owner": owner, "state": state, "delivered": delivered, "dispatch": {"c": text}}))


async def store_output(app, run, text, *, who=OWNER):
    store, raw = app.state.pc_output_store, text.encode()
    owner = dict(user_id=who, subject_id="subject", run_id=run, device_id="device")
    begun = await store.begin_pc_output(
        **owner, source="pc_tool", size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    await store.append_pc_output(
        **owner, upload_id=begun["upload_id"], offset=0, data=base64.b64encode(raw).decode())
    done = await store.finish_pc_output(**owner, upload_id=begun["upload_id"])
    await asyncio.gather(*store._receipt_tasks)
    return done


def leftovers(app, tmp_path, words):
    found = []
    db = app.state.queue_database.connection
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        for row in db.execute(f"SELECT * FROM {table}"):
            for column in row.keys():
                value = str(row[column])
                if words in value or base64.b64encode(words.encode()).decode()[:-4] in value:
                    found.append(f"{table}.{column}")
    for path in tmp_path.rglob("*"):
        if path.is_file() and words.encode() in path.read_bytes():
            found.append(path.relative_to(tmp_path).parts[0] + path.suffix)
    return sorted(set(found))


def snapshot(app, who, run):
    db = app.state.queue_database.connection
    jobs = [r[0] for r in db.execute(
        "SELECT dispatch_id FROM oracle_mesh_dispatch WHERE user_id=? AND run_id=?", (who, run))]
    return [[tuple(row) for row in db.execute(f"SELECT * FROM {table} WHERE dispatch_id=?", (job,))]
            for job in jobs for table in ("oracle_mesh_dispatch", "queue_background_dispatch",
                                          "oracle_mesh_page_result", "oracle_mesh_result_attempts")]


class Door:
    """The Chat host's client, against the real door; it may be down or from before the call."""

    def __init__(self, app, mode="down"):
        self.app, self.mode, self.asked = app, mode, []

    async def call(self, method, **arguments):
        if self.mode == "down":
            raise QueueUnavailable("down", unanswered=True)
        self.asked.append(method)
        if self.mode == "old" and method == "forget_run_records":
            method = "no_such_call"
        response = await _handler(self.app)(
            _Request(self.app.state, {"method": method, "arguments": arguments}))
        if response.status_code != 200:
            raise QueueUnavailable("refused", status_code=response.status_code)
        return _body(response)["result"]

    async def aclose(self):
        return None


@pytest.fixture
def app(tmp_path):
    return _app(output_directory=str(tmp_path / "outputs"), background_jobs_directory=str(tmp_path / "jobs"))


def forget(app, *runs, who=OWNER):
    response = _call(app, {"method": "forget_run_records",
                           "arguments": {"user_id": who, "run_ids": list(runs)}})
    return _body(response)["result"] if response.status_code == 200 else response.status_code


def test_the_run_is_emptied_everywhere_and_its_replay_keys_stay(app, tmp_path):
    job = dispatch(app, 1, "run-1")
    receipt(tmp_path, job)
    reports = app.state.pc_helper_report_store.directory
    reports.mkdir(parents=True, exist_ok=True)
    (reports / (job + ".stdout")).write_text(SECRET)
    asyncio.run(store_output(app, "run-1", SECRET + " output"))
    assert {"oracle_mesh_dispatch.command_text", "oracle_mesh_result_attempts.command_text",
            "oracle_mesh_page_result.frame_base64", "pc_search_cursor.search_query",
            "queue_background_dispatch.job_operation_json", "jobs.log", "outputs.bin",
            "outputs.stdout"} <= set(leftovers(app, tmp_path, SECRET))
    keys = ("SELECT dispatch_id, user_id, run_id, tool_request_ref, tool_call_ref, request_fingerprint, "
            "nonce_sha256, state FROM oracle_mesh_dispatch")
    before = [tuple(row) for row in app.state.queue_database.connection.execute(keys)]
    for _ in range(2):  # asking again finds nothing more to do
        assert forget(app, "run-1", "run-without-pc-work") == {
            "cleared": ["run-1", "run-without-pc-work"], "waiting": []}
        assert leftovers(app, tmp_path, SECRET) == []
        assert [tuple(row) for row in app.state.queue_database.connection.execute(keys)] == before
    with pytest.raises(ValueError):  # a copy that arrives late is not kept
        asyncio.run(store_output(app, "run-1", SECRET))
    assert leftovers(app, tmp_path, SECRET) == []


def test_other_runs_and_other_members_keep_everything(app, tmp_path):
    dispatch(app, 1, "run-1")
    receipt(tmp_path, dispatch(app, 2, "run-2"), text="other-run")
    receipt(tmp_path, dispatch(app, 3, "run-1", who=OTHER), who=OTHER, text="other-member")

    async def outputs():
        return [await store_output(app, "run-2", "kept one"),
                await store_output(app, "run-1", "kept two", who=OTHER)]

    refs = asyncio.run(outputs())
    others = [snapshot(app, OWNER, "run-2"), snapshot(app, OTHER, "run-1")]
    assert forget(app, "run-1")["cleared"] == ["run-1"]
    assert [snapshot(app, OWNER, "run-2"), snapshot(app, OTHER, "run-1")] == others
    assert "jobs.log" in leftovers(app, tmp_path, "other-run")
    assert "jobs.log" in leftovers(app, tmp_path, "other-member")
    read = app.state.pc_output_store.read_pc_output
    for ref, who, run in ((refs[0], OWNER, "run-2"), (refs[1], OTHER, "run-1")):
        page = asyncio.run(read(user_id=who, subject_id="subject", run_id=run, device_id="device",
                                handle=ref["handle"], offset=0, length=100))
        assert "kept" in str(page)


@pytest.mark.parametrize("case", ["queued", "running", "undelivered", "receipt_running"])
def test_work_that_is_not_over_is_left_alone_until_it_is(app, tmp_path, case):
    db = app.state.queue_database.connection
    dispatch(app, 1, "run-1")  # an ended command of the same run waits with it
    job = dispatch(app, 2, "run-1", **{
        "queued": dict(state="pending", expires=LATER),
        "running": dict(state="pending", claimed=LATER)}.get(case, {}))
    if case == "undelivered":
        receipt(tmp_path, job, delivered=False)
    if case == "receipt_running":
        receipt(tmp_path, job, state="running", delivered=False)
    before = snapshot(app, OWNER, "run-1")
    assert forget(app, "run-1") == {"cleared": [], "waiting": ["run-1"]}
    assert snapshot(app, OWNER, "run-1") == before
    db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (job,))
    receipt(tmp_path, job)
    assert forget(app, "run-1") == {"cleared": ["run-1"], "waiting": []}
    assert leftovers(app, tmp_path, SECRET) == []


def test_a_command_nobody_took_before_its_deadline_ends_and_is_emptied(app, tmp_path):
    dispatch(app, 1, "run-1", state="pending")
    assert forget(app, "run-1")["cleared"] == ["run-1"]
    row = app.state.queue_database.connection.execute(
        "SELECT state, termination, command_text FROM oracle_mesh_dispatch").fetchone()
    assert tuple(row) == ("failed", "cancelled", None)


def test_a_stop_halfway_is_finished_by_the_next_call(app, tmp_path, monkeypatch):
    receipt(tmp_path, dispatch(app, 1, "run-1"))
    asyncio.run(store_output(app, "run-1", SECRET))
    real = app.state.queue_database.batch

    async def broken(_statements):
        raise sqlite3.OperationalError("disk")

    monkeypatch.setattr(app.state.pc_run_records_store, "db", SimpleNamespace(
        prepare=app.state.queue_database.prepare, batch=broken))
    assert forget(app, "run-1") == 502
    monkeypatch.setattr(app.state.pc_run_records_store, "db", app.state.queue_database)
    assert app.state.queue_database.batch == real
    assert forget(app, "run-1")["cleared"] == ["run-1"]
    assert leftovers(app, tmp_path, SECRET) == []


def test_a_wrong_request_is_refused(app):
    for arguments in ({"user_id": "", "run_ids": []}, {"user_id": OWNER, "run_ids": "run-1"},
                      {"user_id": OWNER, "run_ids": [""]}, {"user_id": OWNER, "run_ids": [1]}):
        assert _call(app, {"method": "forget_run_records", "arguments": arguments}).status_code == 502


def test_chat_and_queue_finish_the_deletion_together(app, tmp_path):
    """The Chat pass against the real door: down, then an older queue, then this one."""
    dispatch(app, 1, "run-1")
    chat = sqlite3.connect(":memory:", isolation_level=None)
    chat.row_factory = sqlite3.Row
    chat.executescript(
        "CREATE TABLE conversations(id TEXT); CREATE TABLE claw_run_history(id TEXT, user_id TEXT, "
        "run_id TEXT, title TEXT, status TEXT, updated_at TEXT, conversation_id TEXT);")
    chat.execute("INSERT INTO claw_run_history VALUES ('1',?,'run-1',' ','completed',?,'gone')", (OWNER, PAST))

    client = Door(app)
    for client.mode, title in (("down", " "), ("old", " "), ("new", "")):
        asyncio.run(clear_purged_pc_records(SqliteD1(chat), client))
        assert chat.execute("SELECT title FROM claw_run_history").fetchone()[0] == title
        assert (leftovers(app, tmp_path, SECRET) == []) is (client.mode == "new")


def _chat_rig():
    path = (Path(__file__).resolve().parents[2]
            / "padiem-chat" / "tests" / "_support" / "connector_retention_rig.py")
    spec = importlib.util.spec_from_file_location("connector_retention_rig", path)
    rig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rig)
    return rig


def test_a_connector_conversation_past_its_period_empties_the_queue_too(app, tmp_path, monkeypatch):
    """The daily pass itself, on a migrated Chat database, against the real queue."""
    rig = _chat_rig()
    folder = tmp_path / "chat"
    folder.mkdir()
    host, door = rig.open_host(folder), Door(app)
    monkeypatch.setattr("app.local_cpython.local_data_dir", lambda: folder)
    monkeypatch.setattr("app.queue_store_proxy.build_queue_client", lambda env: door)

    def conversation(day, **options):
        return asyncio.run(rig.connector_conversation(host, day=day, calls=1, idle_days=30, **options))

    ended, (ended_run,) = conversation("2026-11-26")
    working, (working_run,) = conversation("2026-11-27", status="running")
    # An earlier pass removed this conversation before runs were marked.
    earlier, (earlier_run,) = conversation("2026-11-28")
    host.connection.execute("DELETE FROM messages WHERE conversation_id=?", (earlier,))
    host.connection.execute("DELETE FROM conversations WHERE id=?", (earlier,))
    host.connection.commit()

    who = rig.OWNER
    words = "words of the ended work"
    receipt(tmp_path, dispatch(app, 1, ended_run, who=who, text=words), who=who, text=words)
    asyncio.run(store_output(app, ended_run, words + " output", who=who))
    dispatch(app, 2, working_run, who=who, state="pending", expires=LATER)
    dispatch(app, 3, earlier_run, who=who)
    dispatch(app, 4, ended_run, who=OTHER)
    untouched = ((who, working_run), (who, earlier_run), (OTHER, ended_run))
    before = [snapshot(app, *owner_and_run) for owner_and_run in untouched]

    def night(mode):
        door.mode = mode
        line = asyncio.run(connector_retention._run_once_async(
            connector_retention.Periods(conversations=1), dry_run=False))
        assert line.startswith(connector_retention.STATUS_PREFIX + "ok ")
        assert [snapshot(app, *owner_and_run) for owner_and_run in untouched] == before
        assert rig.remains(host, working)[0] == 1
        return leftovers(app, tmp_path, words)

    # An older queue names the work it still has, but cannot empty anything yet.
    assert night("old")
    assert rig.remains(host, ended) == (0, 0, 0, 0)
    assert night("down")
    assert night("new") == []
    assert door.asked[-1] == "forget_run_records"
    # The rows that refuse a repeated command stay, and the PC is sent nothing new.
    assert app.state.queue_database.connection.execute(
        "SELECT COUNT(*) FROM oracle_mesh_dispatch").fetchone()[0] == 4
    asked = door.asked.count("forget_run_records")
    assert night("new") == []
    assert door.asked.count("forget_run_records") == asked
    host.connection.close()
