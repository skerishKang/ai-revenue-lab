"""#9315 — a slow write says where its time went.

The slow-statement line used to carry one number for a write. On this host that
number mixes three different waits (another process's write, the statement, the
commit and whatever SQLite runs inside the commit), and they have different
fixes. These tests pin the line that tells them apart, and that splitting the
time changes nothing a write does.
"""
import asyncio
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

from app import d1_sqlite as d1_module
from app import sqlite_write_phases as phases_module
from app.d1_sqlite import SqliteD1, _log_slow_sql, connect
from app.request_telemetry import _CURRENT_REQUEST_ID

REQUEST = "synthetic-phase-request"
LINE = re.compile(
    r"sqlite_slow_execute request_id=(?P<request>[a-z-]+) operation=(?P<operation>[a-z_]+) "
    r"duration_ms=(?P<duration_ms>\d+)(?P<rest>(?: [a-z_]+=[a-z0-9_]+)*)\Z")
NUMBERS = {"wait_ms", "lock_ms", "statement_ms", "commit_ms", "statements", "checkpoint"}
INSERT = "INSERT INTO note (body, pause) VALUES (?, snooze(?))"


def _database(tmp_path, *, threaded=False, journal="wal"):
    path = str(tmp_path / "chat.sqlite3")
    if journal == "wal":
        connection = connect(path)
    else:
        connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        connection.row_factory = sqlite3.Row
    connection.execute(
        "CREATE TABLE note (id INTEGER PRIMARY KEY, body TEXT UNIQUE, pause INTEGER)")

    def snooze(milliseconds):
        time.sleep(milliseconds / 1000)
        return milliseconds

    # A statement that is slow by a known amount, on any disk.
    connection.create_function("snooze", 1, snooze)
    return SqliteD1(connection, threaded=threaded), path


async def _close(db):
    await db.close_readers()
    db.connection.close()


class _InRequest:
    def __enter__(self):
        self._token = _CURRENT_REQUEST_ID.set(REQUEST)

    def __exit__(self, *_):
        _CURRENT_REQUEST_ID.reset(self._token)


def _slow_lines(capsys):
    """Every slow line printed since the last look, as a dict of its fields."""
    parsed = []
    for line in capsys.readouterr().out.splitlines():
        if not line.startswith("sqlite_slow_execute"):
            continue
        match = LINE.match(line)
        assert match, line
        fields = {"request": match["request"], "operation": match["operation"],
                  "duration_ms": int(match["duration_ms"]), "line": line}
        for part in match["rest"].split():
            key, value = part.split("=")
            fields[key] = int(value) if key in NUMBERS else value
        parsed.append(fields)
    return parsed


@pytest.mark.asyncio
async def test_a_slow_write_says_how_long_the_lock_the_statement_and_the_commit_took(
        tmp_path, capsys):
    db, _ = _database(tmp_path)
    try:
        with _InRequest():
            await db.prepare(INSERT).bind("slow statement", 150).run()
        (line,) = _slow_lines(capsys)
        assert line["request"] == REQUEST and line["operation"] == "insert_note"
        assert line["statement_ms"] >= 120
        assert line["lock_ms"] < 60 and line["commit_ms"] < line["statement_ms"]
        # The three parts are pieces of the one duration the line always had.
        parts = line["lock_ms"] + line["statement_ms"] + line["commit_ms"]
        assert parts <= line["duration_ms"] + 2
        assert line["duration_ms"] - parts < 60
    finally:
        await _close(db)


class _Clock:
    now = 100.0


class _CostedConnection(sqlite3.Connection):
    """Each kind of statement moves the test clock by its own known amount."""

    clock = None
    costs = {"BEGIN IMMEDIATE": 0.1, "INSERT": 0.2, "COMMIT": 0.4, "ROLLBACK": 0.05}

    def execute(self, sql, *parameters):
        for prefix, cost in self.costs.items():
            if sql.startswith(prefix):
                self.clock.now += cost
        return super().execute(sql, *parameters)


@pytest.mark.asyncio
async def test_each_duration_is_the_time_of_its_own_step_and_no_other(
        tmp_path, capsys, monkeypatch):
    clock = _Clock()
    connection = sqlite3.connect(str(tmp_path / "chat.sqlite3"), isolation_level=None,
                                 check_same_thread=False, factory=_CostedConnection)
    connection.clock = clock
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("CREATE TABLE note (id INTEGER PRIMARY KEY, body TEXT UNIQUE)")
    monkeypatch.setattr(d1_module, "perf_counter", lambda: clock.now)
    db = SqliteD1(connection)
    insert = "INSERT INTO note (body) VALUES (?)"
    try:
        with _InRequest():
            await db.prepare(insert).bind("one").run()
            await db.batch([db.prepare(insert).bind("two"), db.prepare(insert).bind("three")])
            with pytest.raises(sqlite3.IntegrityError):
                await db.prepare(insert).bind("one").run()
        single, batch, failed = _slow_lines(capsys)
        prefix = "sqlite_slow_execute request_id=%s operation=" % REQUEST
        assert single["line"] == (
            prefix + "insert_note duration_ms=700 wait_ms=0 lock_ms=100 statement_ms=200 "
            "commit_ms=400")
        assert batch["line"] == (
            prefix + "batch duration_ms=900 wait_ms=0 statements=2 first=insert_note "
            "lock_ms=100 statement_ms=400 commit_ms=400")
        # The statement raised: its time is counted up to there, and it never committed.
        assert failed["line"] == (
            prefix + "insert_note duration_ms=350 wait_ms=0 lock_ms=100 statement_ms=200")
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_a_write_that_waited_for_another_connection_s_write_reports_it_as_lock_time(
        tmp_path, capsys):
    db, path = _database(tmp_path)
    other = connect(path)
    try:
        other.execute("BEGIN IMMEDIATE")
        other.execute("INSERT INTO note (body) VALUES ('held')")
        release = threading.Timer(0.4, lambda: other.execute("COMMIT"))
        release.start()
        with _InRequest():
            await db.prepare(INSERT).bind("waited", 0).run()
        release.join()
        (line,) = _slow_lines(capsys)
        assert line["lock_ms"] >= 250
        assert line["statement_ms"] < 100 and line["commit_ms"] < 100
        assert line["statement_ms"] + line["commit_ms"] < line["lock_ms"]
    finally:
        other.close()
        await _close(db)


@pytest.mark.asyncio
async def test_a_write_that_never_got_the_lock_says_how_long_it_asked(tmp_path, capsys):
    db, path = _database(tmp_path)
    other = connect(path)
    try:
        db.connection.execute("PRAGMA busy_timeout = 200")
        other.execute("BEGIN IMMEDIATE")
        with _InRequest():
            with pytest.raises(sqlite3.OperationalError):
                await db.prepare(INSERT).bind("refused", 0).run()
        (line,) = _slow_lines(capsys)
        assert line["lock_ms"] >= 150
        # It never ran, so it claims no statement time and no commit.
        assert "statement_ms" not in line and "commit_ms" not in line
        other.execute("ROLLBACK")
        # Nothing was left open on the one connection every later write uses.
        assert not db.connection.in_transaction
        await db.prepare(INSERT).bind("after", 0).run()
        assert await db.prepare("SELECT body FROM note").all() == [{"body": "after"}]
    finally:
        other.close()
        await _close(db)


def _wal_frames(path):
    """Frames the WAL file has room for so far (it only grows until it is truncated)."""
    return (os.path.getsize(path + "-wal") - 32) // (4096 + 24)


@pytest.mark.asyncio
async def test_the_commit_that_ran_a_checkpoint_says_so_and_the_others_do_not(tmp_path, capsys):
    db, path = _database(tmp_path)
    try:
        db.connection.execute("PRAGMA wal_autocheckpoint = 40")
        for count in range(200):
            if _wal_frames(path) >= 30:
                break
            await db.prepare(INSERT).bind("filler %d" % count, 0).run()
        assert 30 <= _wal_frames(path) < 40

        with _InRequest():
            # Below the autocheckpoint size: the commit only appends to the WAL.
            await db.prepare(INSERT).bind("append", 80).run()
            # This one fills the WAL, so SQLite checkpoints inside its COMMIT.
            await db.prepare(INSERT).bind("x" * 100_000, 80).run()
            # The first commit after a complete checkpoint starts the WAL again.
            await db.prepare(INSERT).bind("fresh", 80).run()
            # Starts the WAL again and fills it in one commit.
            await db.prepare(INSERT).bind("y" * 200_000, 80).run()
        appended, checkpointed, restarted, refilled = _slow_lines(capsys)
        assert "checkpoint" not in appended
        assert checkpointed["checkpoint"] == 1
        assert "checkpoint" not in restarted
        assert refilled["checkpoint"] == 1
        for line in (appended, checkpointed, restarted, refilled):
            assert {"lock_ms", "statement_ms", "commit_ms"} <= set(line)
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_a_checkpoint_is_reported_when_it_wrote_the_database_file(tmp_path, capsys):
    db, path = _database(tmp_path)
    reader = connect(path)
    try:
        db.connection.execute("PRAGMA wal_autocheckpoint = 40")
        for count in range(200):
            if _wal_frames(path) >= 30:
                break
            await db.prepare(INSERT).bind("filler %d" % count, 0).run()
        # A reader that keeps its snapshot: a checkpoint may copy only pages
        # nobody has written since. The next write rewrites every page there is.
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM note").fetchone()
        size = os.path.getsize(path)

        with _InRequest():
            await db.prepare(INSERT).bind("x" * 100_000, 80).run()
            await db.prepare(INSERT).bind("behind the reader", 80).run()
            assert os.path.getsize(path) == size
            reader.execute("ROLLBACK")
            await db.prepare(INSERT).bind("reader gone", 80).run()
        held_back, still_held, released = _slow_lines(capsys)
        # SQLite tried twice and had no page it was allowed to copy.
        assert "checkpoint" not in held_back and "checkpoint" not in still_held
        assert released["checkpoint"] == 1 and os.path.getsize(path) > size
    finally:
        reader.close()
        await _close(db)


@pytest.mark.asyncio
async def test_a_slow_batch_has_a_line_of_its_own(tmp_path, capsys):
    db, _ = _database(tmp_path)
    try:
        with _InRequest():
            results = await db.batch([
                db.prepare("UPDATE note SET pause = snooze(?) WHERE body = ?").bind(0, "none"),
                db.prepare(INSERT).bind("in a batch", 150),
            ])
        assert [result["meta"]["changes"] for result in results] == [0, 1]
        (line,) = _slow_lines(capsys)
        assert line["operation"] == "batch" and line["statements"] == 2
        assert line["first"] == "update_note"
        assert line["statement_ms"] >= 120 and line["lock_ms"] < 60
        assert "commit_ms" in line and "checkpoint" not in line
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_a_write_that_queued_behind_another_one_in_this_process_reports_that_wait(
        tmp_path, capsys):
    db, _ = _database(tmp_path, threaded=True)
    try:
        with _InRequest():
            holder = asyncio.create_task(db.prepare(INSERT).bind("holder", 400).run())
            await asyncio.sleep(0.1)
            await db.prepare(INSERT).bind("queued", 0).run()
            await holder
        by_time = sorted(_slow_lines(capsys), key=lambda line: line["statement_ms"])
        queued, holding = by_time
        assert holding["statement_ms"] >= 350 and holding["wait_ms"] < 100
        # Short in itself, slow for its caller: the line exists because it waited.
        assert queued["wait_ms"] >= 200
        assert queued["duration_ms"] < 100 and queued["lock_ms"] < 60
    finally:
        await _close(db)


def test_the_line_is_printed_only_past_the_threshold_wait_included(capsys):
    statement = "UPDATE note SET pause = 1 WHERE body = 'private-value'"
    with _InRequest():
        _log_slow_sql(statement, 49.0, wait_ms=0.0)
        _log_slow_sql(statement, 20.0, wait_ms=29.0)
        assert _slow_lines(capsys) == []
        _log_slow_sql(statement, 50.0, wait_ms=0.0)
        _log_slow_sql(statement, 20.0, wait_ms=30.0)
        _log_slow_sql(None, 500.0, wait_ms=0.0)  # nothing to name: nothing to print
        first, second = _slow_lines(capsys)
    assert (first["duration_ms"], first["wait_ms"]) == (50, 0)
    assert (second["duration_ms"], second["wait_ms"]) == (20, 30)
    assert "private-value" not in first["line"] + second["line"]


@pytest.mark.asyncio
async def test_outside_a_request_nothing_is_printed_and_the_file_is_not_looked_at(
        tmp_path, capsys, monkeypatch):
    db, _ = _database(tmp_path)
    reads = []
    real = phases_module.file_stamp
    monkeypatch.setattr(phases_module, "file_stamp", lambda path: reads.append(path) or real(path))
    try:
        await db.prepare(INSERT).bind("no request", 80).run()
        await db.batch([db.prepare(INSERT).bind("no request batch", 80)])
        assert _slow_lines(capsys) == [] and reads == []
        with _InRequest():
            await db.prepare(INSERT).bind("in a request", 80).run()
        # Once before the COMMIT and once after it.
        assert len(reads) == 2 and len(_slow_lines(capsys)) == 1
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_the_line_carries_counts_and_durations_and_no_text_value_or_path(tmp_path, capsys):
    db, path = _database(tmp_path)
    try:
        with _InRequest():
            await db.prepare(INSERT).bind("private body text", 80).run()
            await db.batch([db.prepare(INSERT).bind("another private body", 80)])
        lines = _slow_lines(capsys)
        assert len(lines) == 2
        for line in lines:
            extra = set(line) - {"request", "operation", "duration_ms", "line"}
            assert extra <= NUMBERS | {"first"}
            assert line.get("first", "insert_note") == "insert_note"
            for leaked in ("private", "body text", "VALUES", "snooze", tmp_path.name, "sqlite3"):
                assert leaked not in line["line"]
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_a_lone_write_takes_the_write_lock_first_and_other_statements_run_as_before(
        tmp_path):
    db, _ = _database(tmp_path)
    seen = []
    try:
        db.connection.set_trace_callback(seen.append)
        await db.prepare(INSERT).bind("traced", 0).run()
        order = [next(i for i, sql in enumerate(seen) if sql.startswith(prefix))
                 for prefix in ("BEGIN IMMEDIATE", "INSERT INTO note", "SELECT CHANGES()", "COMMIT")]
        assert order == sorted(order)

        del seen[:]
        # Not a lone write: a read sent to the writer, and a write-shaped
        # statement behind WITH. Neither is given a transaction it did not ask for.
        assert await db.prepare(
            "SELECT body, changes() AS n FROM note").all() == [{"body": "traced", "n": 1}]
        await db.prepare(
            "WITH source(body) AS (SELECT 'from with') INSERT INTO note (body) SELECT body FROM source"
        ).run()
        assert not any(sql.startswith(("BEGIN", "COMMIT")) for sql in seen)

        # Every kind of lone write, however it is spelled.
        for statement in ("UPDATE note SET pause = 1", "DELETE FROM note WHERE id < 0",
                          "REPLACE INTO note (id, body) VALUES (1, 'replaced')",
                          "\n  insert into note (body) values ('lower case')"):
            del seen[:]
            await db.prepare(statement).run()
            assert seen[0].startswith("BEGIN IMMEDIATE") and seen[-1] == "COMMIT", statement
    finally:
        db.connection.set_trace_callback(None)
        await _close(db)


@pytest.mark.asyncio
async def test_a_single_write_answers_and_commits_exactly_as_before(tmp_path):
    db, path = _database(tmp_path)
    reader = connect(path)
    try:
        inserted = await db.prepare(INSERT).bind("one", 0).run()
        assert inserted["meta"] == {"changes": 1, "rows_written": 1, "last_row_id": 1}
        # Committed when the call returns: another connection sees it at once.
        assert reader.execute("SELECT body FROM note").fetchall()[0][0] == "one"

        returned = await db.prepare(
            "INSERT INTO note (body) VALUES (?) RETURNING id, body").bind("two").first()
        assert returned == {"id": 2, "body": "two"}
        updated = await db.prepare(
            "UPDATE note SET pause = 7 WHERE id > 0 RETURNING id").all()
        assert [row["id"] for row in updated] == [1, 2]
        missed = await db.prepare("UPDATE note SET pause = 9 WHERE body = ?").bind("absent").run()
        assert missed["meta"]["changes"] == 0
        removed = await db.prepare("DELETE FROM note WHERE id = ?").bind(1).run()
        assert removed["meta"]["changes"] == 1
        assert [tuple(row) for row in reader.execute("SELECT id, pause FROM note")] == [(2, 7)]
        assert not db.connection.in_transaction
    finally:
        reader.close()
        await _close(db)


@pytest.mark.asyncio
async def test_a_write_that_fails_changes_nothing_and_leaves_no_transaction_open(tmp_path):
    db, _ = _database(tmp_path)
    try:
        await db.prepare(INSERT).bind("taken", 0).run()
        with pytest.raises(sqlite3.IntegrityError):
            await db.prepare(INSERT).bind("taken", 0).run()
        assert not db.connection.in_transaction
        await db.prepare(INSERT).bind("next", 0).run()
        assert await db.prepare("SELECT body FROM note ORDER BY id").all() == [
            {"body": "taken"}, {"body": "next"}]
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_a_write_inside_a_transaction_someone_else_opened_stays_inside_it(tmp_path):
    db, _ = _database(tmp_path)
    try:
        db.connection.execute("BEGIN")
        await db.prepare(INSERT).bind("uncommitted", 0).run()
        # The binding neither committed nor ended a transaction it did not start.
        assert db.connection.in_transaction
        db.connection.execute("ROLLBACK")
        assert await db.prepare("SELECT COUNT(*) AS n FROM note").first() == {"n": 0}
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_a_connection_that_opens_its_own_transactions_is_left_to_do_so(tmp_path):
    connection = sqlite3.connect(str(tmp_path / "implicit.sqlite3"), check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE note (id INTEGER PRIMARY KEY, body TEXT)")
    connection.commit()
    db = SqliteD1(connection)
    seen = []
    try:
        connection.set_trace_callback(seen.append)
        await db.prepare("INSERT INTO note (body) VALUES (?)").bind("pending").run()
        # The sqlite3 module began this transaction and still holds it; the
        # binding added no BEGIN IMMEDIATE and no COMMIT of its own.
        assert connection.in_transaction
        assert not any(sql.startswith(("BEGIN IMMEDIATE", "COMMIT")) for sql in seen)
        connection.rollback()
        assert await db.prepare("SELECT COUNT(*) AS n FROM note").first() == {"n": 0}
    finally:
        connection.set_trace_callback(None)
        connection.close()


@pytest.mark.asyncio
async def test_a_database_without_a_wal_still_gets_the_three_durations(tmp_path, capsys):
    db, _ = _database(tmp_path, journal="delete")
    try:
        with _InRequest():
            await db.prepare(INSERT).bind("rollback journal", 80).run()
        (line,) = _slow_lines(capsys)
        assert {"lock_ms", "statement_ms", "commit_ms"} <= set(line)
        # Without a WAL every commit writes the database file; that is no checkpoint.
        assert "checkpoint" not in line
    finally:
        await _close(db)


_OTHER_PROCESS = """
import sqlite3, sys
connection = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=0)
try:
    connection.execute("BEGIN IMMEDIATE")
except sqlite3.OperationalError:
    print("locked")
else:
    connection.execute("ROLLBACK")
    print("got the write lock")
"""


@pytest.mark.asyncio
async def test_looking_at_the_database_file_never_lets_go_of_this_process_s_write_lock(tmp_path):
    """Closing any descriptor of a file drops this process's locks on it (POSIX).

    So the look must not open the database, its WAL or its WAL index. Another
    process is the only one that can tell: it must still find the database
    locked after this process, holding the write lock, has looked.
    """
    db, path = _database(tmp_path)

    def other_process():
        return subprocess.run([sys.executable, "-c", _OTHER_PROCESS, path], capture_output=True,
                              text=True, timeout=60).stdout.strip()

    try:
        await db.prepare(INSERT).bind("row", 0).run()
        assert other_process() == "got the write lock"
        db.connection.execute("BEGIN IMMEDIATE")
        assert other_process() == "locked"
        watched = phases_module.wal_database_path(db.connection)
        assert watched == path and phases_module.file_stamp(watched) is not None
        assert db._file_stamp() == phases_module.file_stamp(watched)
        assert other_process() == "locked"
        db.connection.execute("ROLLBACK")
        assert other_process() == "got the write lock"
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_the_stamp_changes_when_the_file_is_written_and_is_unknown_without_a_file(tmp_path):
    target = tmp_path / "plain.bin"
    assert phases_module.file_stamp(str(target)) is None
    assert phases_module.file_stamp(None) is None and phases_module.file_stamp("") is None
    target.write_bytes(b"one")
    first = phases_module.file_stamp(str(target))
    assert first == phases_module.file_stamp(str(target))
    target.write_bytes(b"three")
    assert phases_module.file_stamp(str(target)) != first
    memory = sqlite3.connect(":memory:")
    try:
        assert phases_module.wal_database_path(memory) is None
    finally:
        memory.close()


@pytest.mark.asyncio
async def test_a_look_that_breaks_never_fails_the_write(tmp_path, capsys, monkeypatch):
    db, _ = _database(tmp_path)

    def broken(path):
        raise RuntimeError("diagnostic look failed")

    monkeypatch.setattr(phases_module, "file_stamp", broken)
    try:
        with _InRequest():
            await db.prepare(INSERT).bind("still written", 80).run()
        assert await db.prepare("SELECT body FROM note").all() == [{"body": "still written"}]
        (line,) = _slow_lines(capsys)
        assert "commit_ms" in line and "checkpoint" not in line
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_the_idle_checkpoint_line_says_how_long_the_checkpoint_took(capsys):
    from app.local_cpython import run_wal_checkpoint_loop

    reports = [{"skipped": "recent_activity"}, {"busy": 0, "log": 3, "checkpointed": 3}]

    class Owner:
        held = True

    class Database:
        async def checkpoint_if_idle(self, **options):
            report = reports.pop(0)
            if "skipped" not in report:
                await asyncio.sleep(0.08)
            if not reports:
                raise asyncio.CancelledError
            return report

    reports.append({"skipped": "stop"})
    with pytest.raises(asyncio.CancelledError):
        await run_wal_checkpoint_loop(Database(), Owner(), period=0.01)
    lines = [line for line in capsys.readouterr().out.splitlines() if "wal_checkpoint" in line]
    assert len(lines) == 1
    match = re.fullmatch(
        r"\[local\] wal_checkpoint busy=0 log=3 checkpointed=3 duration_ms=(\d+)", lines[0])
    assert match and 60 <= int(match[1]) < 2000
