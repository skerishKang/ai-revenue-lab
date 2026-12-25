"""A write of the queue's that takes over a second says once where the time went, and nothing about whose it was."""
from __future__ import annotations

import logging
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time

import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat"), QUEUE.parents[1] / "packages" / "padiem-ai-core",
              Path(__file__).resolve().parent / "_support"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import slow_write  # noqa: E402
from app.d1_sqlite import SqliteD1, connect  # noqa: E402
from queue_helper_file_rig import NODE, OWNER, Rig, run  # noqa: E402

LINE = re.compile(
    r"queue_slow_write operation=(?P<operation>[a-z_]+) tx=(?P<tx>begin|savepoint|single) total_ms=(?P<total>\d+) "
    r"lock_ms=(?P<lock>\d+) statement_ms=(?P<statement>\d+) commit_ms=(?P<commit>\d+) "
    r"checkpoint=(?P<checkpoint>[01]) failed=(?P<failed>[01])")
SECRET = "비밀 명령 내용"


def lines(caplog):
    said = [record.getMessage() for record in caplog.records if record.name == "padiem_mesh_queue.slow_write"]
    found = [LINE.fullmatch(line) for line in said]
    assert all(found), said
    return [{name: value if name in ("operation", "tx") else int(value) for name, value in one.groupdict().items()}
            for one in found]


@pytest.fixture
def clock(monkeypatch):
    """The module's clock; ``slow`` says how long a statement that starts with a word takes."""
    class Clock:
        now, slow = 0.0, {}

        def watch(self, connection):
            def started(sql):
                self.now += next((took for word, took in self.slow.items() if sql.lstrip().startswith(word)), 0.0)
            connection.set_trace_callback(started)
            return connection

    clock = Clock()
    clock.slow = {}
    monkeypatch.setattr(slow_write, "perf_counter", lambda: clock.now)
    return clock


@pytest.fixture
def note(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="padiem_mesh_queue.slow_write")
    connection = connect(str(tmp_path / "queue.sqlite3"), factory=slow_write.TimedConnection)
    connection.execute("CREATE TABLE note (id INTEGER PRIMARY KEY, body TEXT)")
    yield connection
    connection.close()


@pytest.mark.parametrize("word, part", [("BEGIN", "lock"), ("INSERT", "statement"), ("COMMIT", "commit")])
def test_each_wait_is_named_apart_for_a_write_through_the_store(note, clock, caplog, word, part):
    clock.watch(note)
    clock.slow = {word: 1.5}
    run(SqliteD1(note).prepare("INSERT INTO note (body) VALUES (?)").bind(SECRET).run())
    (line,) = lines(caplog)
    assert (line["operation"], line["tx"], line["failed"]) == ("insert_note", "begin", 0)
    assert line["total"] == line[part] == 1500 and line["lock"] + line["statement"] + line["commit"] == 1500
    assert SECRET not in caplog.text


def test_a_savepoint_is_timed_to_the_release_that_stores_it(note, clock, caplog):
    clock.watch(note)
    clock.slow = {"UPDATE": 0.4, "RELEASE SAVEPOINT outer": 0.9}
    for sql in ("SAVEPOINT outer", "INSERT INTO note (body) VALUES ('a')", "SAVEPOINT inner",
                "UPDATE note SET body='b'", "ROLLBACK TO SAVEPOINT inner", "RELEASE SAVEPOINT inner"):
        note.execute(sql)
        assert lines(caplog) == []
    note.execute("RELEASE SAVEPOINT outer")
    (line,) = lines(caplog)
    assert (line["operation"], line["tx"], line["total"]) == ("update_note", "savepoint", 1300)
    assert (line["statement"], line["commit"]) == (400, 900)
    assert note.execute("SELECT body FROM note").fetchone()[0] == "a"


def test_up_to_a_second_and_every_read_say_nothing(note, clock, caplog):
    clock.watch(note)
    clock.slow = {"INSERT": 0.5, "COMMIT": 0.49, "SELECT": 30.0, "PRAGMA": 30.0}
    store = SqliteD1(note)
    run(store.prepare("INSERT INTO note (body) VALUES ('a')").run())
    run(store.prepare("SELECT COUNT(*) AS n FROM note").all())
    assert lines(caplog) == []
    # Each transaction starts from nothing: what the last one waited for is not carried on.
    run(store.prepare("INSERT INTO note (body) VALUES ('b')").run())
    assert lines(caplog) == []


def test_a_checkpoint_inside_the_commit_is_said(note, monkeypatch, caplog):
    monkeypatch.setattr(slow_write, "SLOW_WRITE_SECONDS", 0)
    store = SqliteD1(note)
    note.execute("PRAGMA wal_autocheckpoint = 0")
    run(store.prepare("INSERT INTO note (body) VALUES ('a')").run())
    time.sleep(0.05)
    note.execute("PRAGMA wal_autocheckpoint = 1")
    run(store.prepare("INSERT INTO note (body) VALUES (?)").bind("b" * 20000).run())
    assert [line["checkpoint"] for line in lines(caplog)] == [0, 1]


def test_a_lock_another_connection_holds_is_the_lock_and_a_refused_write_is_failed(tmp_path, note, caplog):
    other = sqlite3.connect(str(tmp_path / "queue.sqlite3"), isolation_level=None, check_same_thread=False)
    try:
        other.execute("BEGIN IMMEDIATE")
        letting_go = threading.Timer(1.2, lambda: other.execute("COMMIT"))
        letting_go.start()
        store = SqliteD1(note)
        run(store.prepare("INSERT INTO note (body) VALUES ('a')").run())
        letting_go.join()
        (line,) = lines(caplog)
        assert line["lock"] >= 1000 > line["statement"] + line["commit"] and line["failed"] == 0
        caplog.clear()
        other.execute("BEGIN IMMEDIATE")
        note.execute("PRAGMA busy_timeout = 1100")
        with pytest.raises(sqlite3.OperationalError):
            run(store.prepare("INSERT INTO note (body) VALUES ('b')").run())
        (line,) = lines(caplog)
        assert line["lock"] >= 1000 and line["failed"] == 1
        other.execute("ROLLBACK")
        assert run(store.prepare("INSERT INTO note (body) VALUES ('c')").run())["meta"]["changes"] == 1
    finally:
        other.close()


def test_the_queues_own_jobs_are_covered_and_the_line_names_nobody(tmp_path, clock, caplog):
    caplog.set_level(logging.WARNING, logger="padiem_mesh_queue.slow_write")

    async def go():
        rig = Rig(tmp_path)
        try:
            assert type(rig.db) is slow_write.TimedConnection
            clock.watch(rig.db)
            clock.slow = {"RELEASE SAVEPOINT queue_background_dispatch_create": 2.0}
            dispatch_id = await rig.stage(SECRET)
            clock.slow = {}
            assert rig.db.execute("SELECT state FROM oracle_mesh_dispatch WHERE dispatch_id=?",
                                  (dispatch_id,)).fetchone()[0] == "pending"
            return dispatch_id
        finally:
            rig.db.close()

    dispatch_id = run(go())
    (line,) = lines(caplog)
    assert (line["tx"], line["commit"], line["statement"]) == ("savepoint", 2000, 0)
    assert not [value for value in (dispatch_id, SECRET, OWNER, NODE, str(tmp_path)) if value in caplog.text]
