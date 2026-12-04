"""#9124 item 11 part 2 (queue): a page dispatch's held reply, and the two-worker SQLite file.

A page request is a read-only foreground command the queue projects with its `page`
fields. Its reply is kept by dispatch id until the waiting read takes it. Two Chat
workers share one SQLite file in production, so the two-connection test below reads a
reply written through another connection. Every wait has an end time.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import closing
import json
from datetime import datetime, timedelta, timezone
import pathlib
import sqlite3
import sys
import threading
import time

import pytest

QUEUE = pathlib.Path(__file__).resolve().parents[1]
CHAT = QUEUE.parents[1] / "apps" / "padiem-chat"
for _root in (CHAT, QUEUE):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

import schema  # noqa: E402
from app.d1_sqlite import SqliteD1, connect  # noqa: E402
from app.history import _iso  # noqa: E402
from background_history import QueueHistoryStore, _operation_json  # noqa: E402
from pc_page_store import PAGE_METHODS, PcPageStore  # noqa: E402

from padiem_ai_core.pc_detached_page import PAGE_COMMAND_TEXT, PAGE_MAX_BYTES  # noqa: E402

OWNER = "usr_" + "a" * 32
JOB = "dsp_" + "e" * 32
FRAME = b"PADIEM_DETACHED_PART:6:10:" + base64.b64encode(b"abcdef")
FRAME_B64 = base64.b64encode(FRAME).decode("ascii")
PAGE = {"op": "output_page", "job_id": JOB, "offset": 6, "length": 4}
JOIN_SECONDS = 5


def _run(awaitable):
    return asyncio.run(asyncio.wait_for(awaitable, JOIN_SECONDS))


def _stage(db, number, *, read_only=True, operation=PAGE, kind="command", background=0, state="pending",
           user=OWNER):
    created = datetime.now(timezone.utc)
    dispatch_id = "dsp_" + format(number, "032x")
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, "
        "command_id, tool_request_ref, request_id, revision_ref, evidence_ref, "
        "request_fingerprint, account_ref, workspace_ref, device_id, binding_ref, "
        "node_ref, root_ref, path_relative, file_path, kind, command_text, state, "
        "expires_at, created_at, read_only) VALUES (" + ",".join("?" * 23) + ")",
        (dispatch_id, user, "run-" + str(number), "cmd-" + str(number),
         "tool-" + str(number), "req-" + str(number), "rev-" + str(number),
         "evid-" + str(number), "fingerprint-" + str(number),
         "acct-a", "ws-a", "device-a", "bind-a", "node-a", "C:", "private.txt",
         "command", kind, None, state,
         _iso(created + timedelta(seconds=600)), _iso(created), int(read_only)),
    )
    db.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, job_operation_json) VALUES (?,?,?)",
        (dispatch_id, background, json.dumps(operation, sort_keys=True) if operation else None),
    )
    return dispatch_id


@pytest.fixture
def database(tmp_path):
    with closing(connect(str(tmp_path / "queue.db"))) as db:
        schema.apply(db)
        yield db


def test_the_page_table_is_part_of_the_queue_schema(database):
    names = {row[0] for row in database.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "oracle_mesh_page_result" in names
    assert PAGE_METHODS == {"create_page_dispatch", "store_page_result", "read_page_result"}


def test_a_page_reply_is_kept_by_its_page_dispatch_and_the_first_one_wins(database):
    store = PcPageStore(db=SqliteD1(database))
    dispatch = _stage(database, 1)
    assert _run(store.read_page_result(dispatch_id=dispatch)) is None
    assert _run(store.store_page_result(dispatch_id=dispatch, frame_base64=FRAME_B64)) is True
    assert _run(store.read_page_result(dispatch_id=dispatch)) == FRAME_B64
    other = base64.b64encode(b"PADIEM_DETACHED_PART:0:1:YQ==").decode("ascii")
    _run(store.store_page_result(dispatch_id=dispatch, frame_base64=other))
    assert _run(store.read_page_result(dispatch_id=dispatch)) == FRAME_B64


def test_only_a_page_dispatch_can_hold_a_page_reply(database):
    store = PcPageStore(db=SqliteD1(database))
    writer = _stage(database, 2, read_only=False, operation=None)
    system = _stage(database, 3, kind="read", operation=None)
    listing = _stage(database, 8, operation={"op": "list", "path": "C:/x"})
    for dispatch in (writer, system, listing):
        assert _run(store.store_page_result(dispatch_id=dispatch, frame_base64=FRAME_B64)) is False
        assert _run(store.read_page_result(dispatch_id=dispatch)) is None


@pytest.mark.parametrize(
    "frame", ["", "not base64!", base64.b64encode(b"x" * (PAGE_MAX_BYTES * 2)).decode("ascii"), 5],
    ids=["empty", "malformed", "oversized", "wrong-type"],
)
def test_a_malformed_or_oversized_frame_is_refused(database, frame):
    store = PcPageStore(db=SqliteD1(database))
    dispatch = _stage(database, 4)
    with pytest.raises(ValueError):
        _run(store.store_page_result(dispatch_id=dispatch, frame_base64=frame))
    assert _run(store.read_page_result(dispatch_id=dispatch)) is None


def test_a_malformed_dispatch_id_is_refused_or_unanswered(database):
    store = PcPageStore(db=SqliteD1(database))
    with pytest.raises(ValueError):
        _run(store.store_page_result(dispatch_id="../dsp", frame_base64=FRAME_B64))
    assert _run(store.read_page_result(dispatch_id="../dsp")) is None


def test_a_reply_goes_with_its_dispatch_when_the_dispatch_is_removed(database):
    store = PcPageStore(db=SqliteD1(database))
    dispatch = _stage(database, 5)
    _run(store.store_page_result(dispatch_id=dispatch, frame_base64=FRAME_B64))
    database.execute("DELETE FROM oracle_mesh_dispatch WHERE dispatch_id=?", (dispatch,))
    assert database.execute(
        "SELECT COUNT(*) FROM oracle_mesh_page_result WHERE dispatch_id=?", (dispatch,)).fetchone()[0] == 0


@pytest.mark.parametrize("operation", [
    {**PAGE, "offset": -1},
    {**PAGE, "length": 65537},
    {**PAGE, "offset": True},
    {**PAGE, "extra": 1},
    {"op": "output_page", "job_id": "../x", "offset": 0, "length": 1},
    {k: v for k, v in PAGE.items() if k != "length"},
])
def test_a_malformed_page_operation_is_refused_before_it_is_staged(operation):
    with pytest.raises(Exception):
        _operation_json(operation)


def test_a_valid_page_operation_is_stored_as_canonical_json():
    assert json.loads(_operation_json(PAGE)) == PAGE


class _History:
    def __init__(self):
        self.calls = []

    async def create_oracle_mesh_dispatch(self, **arguments):
        self.calls.append(arguments)
        return {"dispatch_id": "dsp_" + "c" * 32}


JOB_SHELL = {"op": "shell", "detached": True}


def test_a_page_request_copies_the_running_job_and_goes_through_the_create_gate(database):
    job = _stage(database, 9, read_only=False, operation=JOB_SHELL, background=1)
    history = _History()
    store = PcPageStore(db=SqliteD1(database), history=history)
    assert _run(store.create_page_dispatch(user_id=OWNER, job_id=job, offset=6, length=4)) == "dsp_" + "c" * 32
    (call,) = history.calls
    assert call["job_operation"] == {**PAGE, "job_id": job}
    assert call["kind"] == "command" and call["read_only"] is True and call["background"] is False
    assert call["command_text"] == PAGE_COMMAND_TEXT and call["user_mode"] is False
    assert (call["run_id"], call["node_ref"], call["device_id"]) == ("run-9", "node-a", "device-a")
    assert call["command_id"].startswith("page_")
    assert call["expires_at"] > _iso(datetime.now(timezone.utc))


@pytest.mark.parametrize("label, job_kwargs, request_kwargs", [
    ("another owner", {"user": "usr_" + "b" * 32, "operation": JOB_SHELL, "background": 1}, {}),
    ("not detached", {"operation": {"op": "shell", "detached": False}, "background": 1}, {}),
    ("finished", {"operation": JOB_SHELL, "background": 1, "state": "done"}, {}),
    ("not a background job", {"operation": JOB_SHELL, "background": 0}, {}),
    ("range below zero", {"operation": JOB_SHELL, "background": 1}, {"offset": -1}),
    ("range above one page", {"operation": JOB_SHELL, "background": 1}, {"length": 65537}),
])
def test_a_page_request_is_refused_when_it_is_not_a_running_detached_job_of_its_owner(database, label, job_kwargs, request_kwargs):
    job = _stage(database, 10, **job_kwargs)
    history = _History()
    store = PcPageStore(db=SqliteD1(database), history=history)
    request = {"user_id": OWNER, "job_id": job, "offset": 6, "length": 4, **request_kwargs}
    assert _run(store.create_page_dispatch(**request)) is None, label
    assert history.calls == []


def test_a_page_request_without_a_history_or_a_valid_id_stages_nothing(database):
    job = _stage(database, 11, operation=JOB_SHELL, background=1)
    assert _run(PcPageStore(db=SqliteD1(database)).create_page_dispatch(
        user_id=OWNER, job_id=job, offset=0, length=1)) is None
    history = _History()
    store = PcPageStore(db=SqliteD1(database), history=history)
    assert _run(store.create_page_dispatch(user_id=OWNER, job_id="../x", offset=0, length=1)) is None
    assert history.calls == []


def test_the_projection_names_the_page_and_nothing_else_of_the_job(database):
    dispatch = _stage(database, 6)
    store = QueueHistoryStore(SqliteD1(database))
    row = {"dispatch_id": dispatch, "user_id": OWNER, "kind": "command", "read_only": 1}
    projected = _run(store._background_projection(row, include_operation=False))
    assert projected["page"] == {"job_id": JOB, "offset": 6, "length": 4}
    assert "job_operation" not in projected


def test_two_workers_on_one_sqlite_file_see_each_others_replies(tmp_path):
    path = str(tmp_path / "queue.db")
    with closing(connect(path)) as setup:
        schema.apply(setup)
        dispatch = _stage(setup, 7)
    conn_a = connect(path)
    conn_b = connect(path)
    worker_a = SqliteD1(conn_a)
    worker_b = SqliteD1(conn_b)
    try:
        seen = []
        stored = threading.Event()
        errors = []

        def writer():
            try:
                _run(PcPageStore(db=worker_a).store_page_result(dispatch_id=dispatch, frame_base64=FRAME_B64))
                stored.set()
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        def reader():
            deadline = time.monotonic() + JOIN_SECONDS
            while time.monotonic() < deadline:
                frame = _run(PcPageStore(db=worker_b).read_page_result(dispatch_id=dispatch))
                if frame is not None:
                    seen.append(frame)
                    return
                time.sleep(0.02)

        threads = [threading.Thread(target=reader), threading.Thread(target=writer)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(JOIN_SECONDS)
            assert not thread.is_alive(), "a worker did not finish"
        assert not errors and stored.is_set()
        assert seen == [FRAME_B64]
    finally:
        conn_a.close()
        conn_b.close()
