"""#9315: request writes never run a checkpoint; one worker checkpoints beside them.

A request commit used to run SQLite's automatic checkpoint when it filled the
WAL, and the first commit after a checkpoint started a new WAL file. Both sat
inside a request. The Chat host now keeps SQLite's own checkpoint on its
request connections only as a backstop and checkpoints from one worker
process, on its own connection and thread, starting the next WAL there too.

The multi-process tests run real OS processes on one database file: two
request writers and the background checkpointer. In WAL mode nothing but a
checkpoint writes the database file, so a write call across which the
database file changed, while no background checkpoint was running, is a write
that waited for a checkpoint inside itself.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from app import sqlite_settings
from app.d1_sqlite import connect
from app.sqlite_background_checkpoint import (
    BackgroundCheckpointer, host_checkpoint_loop, run_background_checkpoint_loop,
)

FIXTURE = Path(__file__).parent / "fixtures/sqlite_background_checkpoint_9315.py"
#: Two writers make about 2.5 frames per row, so these rounds stay well below
#: the request connection's backstop (BACKSTOP_AUTOCHECKPOINT_PAGES). The two
#: numbers used to be almost equal (400 rounds, ~2,050 frames against a 2,048
#: frame backstop), so whether the backstop checkpointed inside a request came
#: down to whether the background checkpointer kept up on that machine. The
#: assertions below are unchanged: the peak must stay under the backstop and no
#: request write may carry a checkpoint.
ROUNDS = 200
#: Requests write with gaps between them; back-to-back writes from two
#: processes leave no moment for any WAL to start over (SQLite's own included).
PAUSE = 0.002
FRAME = 4096 + 24
HEADER = 32


def _database(tmp_path) -> str:
    path = tmp_path / "chat.sqlite3"
    connection = connect(str(path))
    connection.execute("CREATE TABLE rows (n INTEGER PRIMARY KEY, pid INTEGER NOT NULL, body BLOB)")
    connection.execute("CREATE TABLE one (id INTEGER PRIMARY KEY, value INTEGER NOT NULL)")
    connection.execute("INSERT INTO one VALUES (1, 0)")
    connection.close()
    return str(path)


CHAT_ROOT = Path(__file__).resolve().parents[1]


def _spawn(mode, *arguments):
    """Run the fixture with this app importable, wherever the suite is started.

    The child is a new interpreter: pytest's import path does not reach it and
    the app is not installed as a package, so without this the fixture died with
    `No module named 'app'` and the test failed on a missing import rather than
    on what it checks.
    """
    environment = dict(os.environ)
    inherited = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (str(CHAT_ROOT) + os.pathsep + inherited
                                 if inherited else str(CHAT_ROOT))
    return subprocess.Popen([sys.executable, "-u", str(FIXTURE), mode, *map(str, arguments)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", env=environment)


def _wait_until(predicate, seconds=30):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("the synthetic processes did not reach the expected state")


def _stop(processes):
    for process in processes:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)


def _last_json(stdout: str) -> dict:
    return json.loads(stdout.strip().splitlines()[-1])


def _run(tmp_path, *, autocheckpoint, background):
    database = _database(tmp_path)
    start, stop = tmp_path / "start", tmp_path / "stop"
    ready = [tmp_path / f"ready-{index}" for index in range(2)]
    processes = [_spawn("writer", database, marker, start, ROUNDS, autocheckpoint, PAUSE)
                 for marker in ready]
    checkpointer = None
    if background:
        ready.append(tmp_path / "ready-checkpointer")
        checkpointer = _spawn("checkpointer", database, ready[-1], stop, 32)
        processes.append(checkpointer)
    try:
        _wait_until(lambda: all(marker.exists() for marker in ready))
        start.touch()
        reports = []
        for process in processes[:2]:
            stdout, stderr = process.communicate(timeout=180)
            assert process.returncode == 0, stderr
            reports.append(_last_json(stdout))
        runs = []
        if checkpointer is not None:
            stop.touch()
            stdout, stderr = checkpointer.communicate(timeout=60)
            assert checkpointer.returncode == 0, stderr
            assert "wal_checkpoint_background=failed" not in stdout
            runs = _last_json(stdout)["runs"]
    finally:
        _stop(processes)
    return database, reports, runs


def _inside_requests(reports, runs):
    """Write calls the database file changed across with no background checkpoint running."""
    return [interval for report in reports for interval in report["changed"]
            if not any(run[0] <= interval[1] and interval[0] <= run[1] for run in runs)]


def test_request_writes_never_checkpoint_while_one_process_checkpoints_beside_them(tmp_path):
    database, reports, runs = _run(
        tmp_path, autocheckpoint=sqlite_settings.BACKSTOP_AUTOCHECKPOINT_PAGES, background=True)
    peak = max(report["wal_peak"] for report in reports)
    # SQLite checkpoints inside a commit only once the WAL holds the backstop's
    # frames. The WAL file never got that big, so no request commit could have.
    assert peak < HEADER + sqlite_settings.BACKSTOP_AUTOCHECKPOINT_PAGES * FRAME, peak
    # And every change to the database file came while the background process ran.
    assert _inside_requests(reports, runs) == []
    # The background process did the copying, and started the next WAL itself.
    assert len(runs) >= 2 and any(run[2] for run in runs), runs[:5]
    with sqlite3.connect(database) as connection:
        per_process = dict(connection.execute("SELECT pid, COUNT(*) FROM rows GROUP BY pid"))
    assert per_process == {report["pid"]: ROUNDS for report in reports}


def test_the_previous_setting_checkpoints_inside_request_writes(tmp_path):
    # The same harness sees the old shape: SQLite's checkpoint at its normal
    # size and no background process, so some request write runs it.
    _, reports, runs = _run(tmp_path, autocheckpoint=sqlite_settings.AUTOCHECKPOINT_PAGES, background=False)
    assert runs == []
    assert len(_inside_requests(reports, runs)) >= 1


def _writer(database):
    connection = sqlite3.connect(database, isolation_level=None, check_same_thread=False)
    sqlite_settings.configure_writer(
        connection, autocheckpoint_pages=sqlite_settings.BACKSTOP_AUTOCHECKPOINT_PAGES)
    return connection


def _fill(connection, rows):
    for _ in range(rows):
        connection.execute("INSERT INTO rows (pid, body) VALUES (0, randomblob(3000))")


def test_a_complete_checkpoint_starts_the_next_wal_so_a_request_commit_only_appends(tmp_path):
    database = _database(tmp_path)
    writer = _writer(database)
    worker = BackgroundCheckpointer(database, pages=8)
    wal = database + "-wal"
    try:
        worker.step()
        _fill(writer, 20)
        report = worker.step()
        assert report["reason"] == "size" and report["busy"] == 0
        assert report["checkpointed"] == report["log"] > 0 and report["primed"] is True
        # The next WAL holds the one frame that started it.
        assert os.path.getsize(wal) == HEADER + FRAME
        writer.execute("UPDATE one SET value = value + 1 WHERE id = 1")
        # The request commit appended its frame; it did not start the WAL again.
        assert os.path.getsize(wal) == HEADER + 2 * FRAME
        assert writer.execute("SELECT value FROM one").fetchone()[0] == 1
        assert writer.execute("SELECT COUNT(*) FROM rows").fetchone()[0] == 20
    finally:
        worker.close()
        writer.close()


def test_a_quiet_wal_is_copied_back_once_writes_stop(tmp_path):
    database = _database(tmp_path)
    writer = _writer(database)
    worker = BackgroundCheckpointer(database, pages=1000, quiet_seconds=0.2)
    try:
        worker.step()
        _fill(writer, 3)
        assert worker.step() == {"skipped": "not_due"}
        time.sleep(0.3)
        report = worker.step()
        assert report["reason"] == "quiet" and report["checkpointed"] == report["log"] > 0
        assert worker.step() == {"skipped": "no_new_commit"}
    finally:
        worker.close()
        writer.close()


def test_the_checkpointer_never_waits_for_a_writer(tmp_path):
    database = _database(tmp_path)
    writer = _writer(database)
    other = _writer(database)
    worker = BackgroundCheckpointer(database, pages=8)
    try:
        worker.step()
        _fill(writer, 20)
        other.execute("BEGIN IMMEDIATE")
        other.execute("UPDATE one SET value = 5 WHERE id = 1")
        started = time.monotonic()
        report = worker.step()
        elapsed = time.monotonic() - started
        # The copy ran; starting the next WAL was skipped instead of waited for.
        assert report["checkpointed"] == report["log"] > 0 and report["primed"] is False
        assert elapsed < sqlite_settings.BUSY_TIMEOUT_MS / 1000 / 2
        other.execute("COMMIT")
        # Request connections keep their own wait and durability settings.
        assert other.execute("PRAGMA busy_timeout").fetchone()[0] == sqlite_settings.BUSY_TIMEOUT_MS
        assert other.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert other.execute("SELECT value FROM one").fetchone()[0] == 5
    finally:
        worker.close()
        other.close()
        writer.close()


def test_the_queue_and_other_writers_keep_sqlite_checkpoint_at_its_normal_size(tmp_path):
    connection = connect(str(tmp_path / "queue.sqlite3"))
    try:
        assert connection.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == sqlite_settings.AUTOCHECKPOINT_PAGES
    finally:
        connection.close()


def test_the_host_request_connection_keeps_sqlite_checkpoint_only_as_the_backstop(tmp_path, monkeypatch):
    from app import local_cpython

    monkeypatch.setenv("PADIEM_LOCAL_DEV", "1")
    monkeypatch.delenv("PADIEM_CHAT_CPYTHON_HOST", raising=False)
    monkeypatch.setenv("PADIEM_CHAT_LOCAL_DATA_DIR", str(tmp_path))
    _settings, db, _r2, connection, _host = local_cpython._compose_local_settings_and_bindings()
    try:
        assert connection.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == (
            sqlite_settings.BACKSTOP_AUTOCHECKPOINT_PAGES)
        assert connection.execute("PRAGMA synchronous").fetchone()[0] == 1

        async def idle_loop(_db, _owner):
            return None

        loop = host_checkpoint_loop(db, connection, object(), idle_loop=idle_loop)
        assert loop.__name__ == "run_background_checkpoint_loop"
        loop.close()
        memory = sqlite3.connect(":memory:")
        fallback = host_checkpoint_loop(db, memory, object(), idle_loop=idle_loop)
        assert fallback.__name__ == "idle_loop"
        fallback.close()
        memory.close()
    finally:
        asyncio.run(db.close_readers())
        connection.close()


@pytest.mark.asyncio
async def test_only_the_lock_holder_checkpoints_and_each_checkpoint_is_one_line(capsys):
    class Owner:
        def __init__(self, granted):
            self.held, self.granted = False, granted

        def acquire(self, wait):
            self.held = self.granted
            return self.granted

    class Checkpointer(BackgroundCheckpointer):
        def __init__(self):
            super().__init__("unused", pages=1)
            self.steps = 0

        def step(self):
            self.steps += 1
            return {"reason": "size", "busy": 0, "log": 3, "checkpointed": 3, "primed": True,
                    "checkpoint_took": 0.012, "prime_took": 0.004}

    waiting, holder = Checkpointer(), Checkpointer()
    tasks = [asyncio.create_task(run_background_checkpoint_loop(worker, Owner(granted), period=0.01))
             for worker, granted in ((waiting, False), (holder, True))]
    await asyncio.sleep(0.2)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert waiting.steps == 0 and holder.steps >= 2
    lines = [line for line in capsys.readouterr().out.splitlines() if "wal_checkpoint_background" in line]
    assert len(lines) == holder.steps
    assert lines[0] == ("[local] wal_checkpoint_background reason=size busy=0 log=3 checkpointed=3 "
                        "primed=1 checkpoint_ms=12 prime_ms=4")
