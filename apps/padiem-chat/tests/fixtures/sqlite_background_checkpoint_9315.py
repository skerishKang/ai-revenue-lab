"""Subprocess fixture (#9315): request writers and the background checkpointer on one file."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import sys
import time


def _wait_for(marker: Path) -> None:
    while not marker.exists():
        time.sleep(0.005)


def _stamp(path: str):
    try:
        status = os.stat(path)
    except OSError:
        return None
    return status.st_mtime_ns, status.st_size


async def writer(database, ready, start, rounds, autocheckpoint, pause):
    """Write the way Chat requests do, with a short gap between writes.

    Note every write the database file changed across: in WAL mode nothing
    but a checkpoint writes the database file.
    """
    from app import sqlite_settings
    from app.d1_sqlite import SqliteD1

    connection = sqlite3.connect(database, isolation_level=None, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    sqlite_settings.configure_writer(connection, autocheckpoint_pages=int(autocheckpoint))
    db = SqliteD1(connection, threaded=True)
    wal = database + "-wal"
    Path(ready).touch()
    _wait_for(Path(start))
    changed, wal_peak = [], 0
    for _ in range(int(rounds)):
        began, before = time.monotonic_ns(), _stamp(database)
        await db.prepare("INSERT INTO rows (pid, body) VALUES (?, randomblob(3000))").bind(os.getpid()).run()
        after, ended = _stamp(database), time.monotonic_ns()
        if before != after:
            changed.append([began, ended])
        wal_peak = max(wal_peak, (_stamp(wal) or (0, 0))[1])
        await asyncio.sleep(float(pause))
    connection.close()
    print(json.dumps({"pid": os.getpid(), "changed": changed, "wal_peak": wal_peak}), flush=True)


async def checkpointer(database, ready, stop, pages):
    """Run the host's background checkpoint loop, sped up; note when each checkpoint ran."""
    from app.local_bootstrap import checkpoint_owner_lock
    from app.sqlite_background_checkpoint import BackgroundCheckpointer, run_background_checkpoint_loop

    connection = sqlite3.connect(database, isolation_level=None)
    owner = checkpoint_owner_lock(connection)
    worker = BackgroundCheckpointer(database, pages=int(pages), quiet_seconds=0.2)
    runs, step = [], worker.step

    def timed():
        began = time.monotonic_ns()
        report = step()
        if "skipped" not in report:
            runs.append([began, time.monotonic_ns(), report["primed"]])
        return report

    worker.step = timed
    Path(ready).touch()
    task = asyncio.create_task(run_background_checkpoint_loop(worker, owner, period=0.005))
    while not Path(stop).exists():
        await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    owner.release()
    connection.close()
    print(json.dumps({"runs": runs}), flush=True)


if __name__ == "__main__":
    asyncio.run({"writer": writer, "checkpointer": checkpointer}[sys.argv[1]](*sys.argv[2:]))
