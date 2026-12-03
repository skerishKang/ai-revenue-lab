"""#9315 - checkpoints run beside the requests, never inside one.

Measured on the Chat journal's slow-write lines (#9332), a slow request write
spent its time in COMMIT, in two places SQLite puts inside that call:

* the commit that fills the WAL up to wal_autocheckpoint runs the checkpoint
  before it returns (checkpoint=1 on the slow line);
* the first commit after a checkpoint emptied the WAL starts a new WAL file
  and syncs its header while it holds the write lock, so the other worker's
  writes wait behind it as well.

The Chat host keeps both out of its requests:

* its request connections keep SQLite's own checkpoint only as a backstop
  (sqlite_settings.BACKSTOP_AUTOCHECKPOINT_PAGES). A commit checkpoints by
  itself only when no background checkpoint ran for that long, so the WAL
  stays bounded even with no background checkpoint at all;
* one worker process (the holder of the existing checkpoint lock) runs a
  PASSIVE checkpoint on its own connection and its own thread once the WAL
  holds AUTOCHECKPOINT_PAGES new frames, or once writes stopped for
  IDLE_QUIET_SECONDS. PASSIVE never takes the write lock and never waits for a
  reader or a writer;
* after a checkpoint that copied the whole WAL back, that connection starts
  the next WAL itself with one write that changes nothing (the user_version
  header field rewritten with the value it already has) and trims the WAL file
  to what it wrote. The next request commit only appends. When another process
  holds the write lock at that moment the step is skipped, never waited for,
  and that process's commit starts the WAL as before;
* a step and its report line are one job on the checkpointer's thread, and the
  loop waits for a step already running when the host cancels it (shutdown),
  so a checkpoint that ran is never left unreported.

Durability is unchanged: every connection keeps synchronous=NORMAL, and a
background checkpoint syncs the WAL and then the database file exactly as
SQLite's own checkpoint does. The queue database uses the same d1_sqlite
module and is unchanged: it keeps SQLite's own checkpoint at
AUTOCHECKPOINT_PAGES and runs no background checkpointer.

The WAL size is read with os.stat only. Nothing here opens the database, WAL
or WAL-index file other than through SQLite itself (see sqlite_write_phases).
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import sqlite3
from time import perf_counter

from . import sqlite_settings as sqlite_policy
from .sqlite_write_phases import wal_database_path

__all__ = ["BackgroundCheckpointer", "host_checkpoint_loop", "run_background_checkpoint_loop"]

#: A WAL file starts with a 32-byte header; every frame is one page plus 24 bytes.
_WAL_HEADER = 32
_FRAME_HEADER = 24


class BackgroundCheckpointer:
    """One database file's checkpoints, on a connection no request uses.

    step() and close() run on this object's own single thread (executor), so
    a checkpoint never holds a request's thread, its SqliteD1 lock or its
    connection.
    """

    def __init__(self, path: str, *, pages: int = sqlite_policy.AUTOCHECKPOINT_PAGES,
                 quiet_seconds: float = sqlite_policy.IDLE_QUIET_SECONDS):
        self.path = path
        self._wal = path + "-wal"
        self._pages = pages
        self._quiet = quiet_seconds
        self._connection = None
        self._frame = 0
        # WAL bytes when this checkpointer last looked after a checkpoint.
        self._base = 0
        self._version = None
        # Frames left behind by a previous run are this checkpointer's work too.
        self._pending = True
        self._last_commit = perf_counter()
        self.executor = ThreadPoolExecutor(1, thread_name_prefix="chat-sqlite-checkpoint")

    @classmethod
    def for_connection(cls, connection, **options) -> "BackgroundCheckpointer | None":
        """A checkpointer for this connection's database file; None without a WAL file."""

        path = wal_database_path(connection)
        return cls(path, **options) if path else None

    def _open(self) -> sqlite3.Connection:
        if self._connection is None:
            connection = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
            sqlite_policy.configure_checkpointer(connection)
            self._frame = connection.execute("PRAGMA page_size").fetchone()[0] + _FRAME_HEADER
            self._version = connection.execute("PRAGMA data_version").fetchone()[0]
            self._base = self._wal_bytes()
            self._connection = connection
        return self._connection

    def _wal_bytes(self) -> int:
        try:
            return os.stat(self._wal).st_size
        except OSError:
            return 0

    def step(self) -> dict:
        """Checkpoint when the WAL is due; say what ran, or why nothing did."""

        connection = self._open()
        now = perf_counter()
        # Moves only for another connection's commit: a request, another
        # worker process, a timer-run job.
        version = connection.execute("PRAGMA data_version").fetchone()[0]
        if version != self._version:
            self._version, self._pending, self._last_commit = version, True, now
        if not self._pending:
            return {"skipped": "no_new_commit"}
        if (self._wal_bytes() - self._base) // self._frame >= self._pages:
            reason = "size"
        elif now - self._last_commit >= self._quiet:
            reason = "quiet"
        else:
            return {"skipped": "not_due"}
        started = perf_counter()
        busy, log, checkpointed = connection.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        report = {"reason": reason, "busy": busy, "log": log, "checkpointed": checkpointed,
                  "primed": False, "checkpoint_took": perf_counter() - started, "prime_took": 0.0}
        complete = not busy and log > 0 and checkpointed == log
        if complete:
            started = perf_counter()
            report["primed"] = self._start_next_wal(connection)
            report["prime_took"] = perf_counter() - started
        # A copy that a reader held back is tried again when writes go quiet.
        self._pending = not complete and log != 0
        self._base = self._wal_bytes()
        return report

    @staticmethod
    def _start_next_wal(connection: sqlite3.Connection) -> bool:
        """Start the next WAL here, so the next request commit only appends."""

        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            # Another process is writing right now: its commit starts the WAL.
            return False
        try:
            value = connection.execute("PRAGMA user_version").fetchone()[0]
            connection.execute("PRAGMA user_version = %d" % value)
            connection.execute("COMMIT")
        except BaseException:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        return True

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()


def _report_line(report: dict) -> str:
    return ("[local] wal_checkpoint_background reason=%s busy=%d log=%d checkpointed=%d primed=%d "
            "checkpoint_ms=%d prime_ms=%d" % (
                report["reason"], report["busy"], report["log"], report["checkpointed"],
                int(report["primed"]), round(report["checkpoint_took"] * 1000),
                round(report["prime_took"] * 1000)))


def _step_and_report(checkpointer: BackgroundCheckpointer) -> dict:
    """One step and its line as one job, so a cancel between them cannot split them."""

    report = checkpointer.step()
    if "skipped" not in report:
        print(_report_line(report), flush=True)
    return report


async def run_background_checkpoint_loop(checkpointer: BackgroundCheckpointer, owner, *,
                                         period: float = sqlite_policy.BACKGROUND_CHECK_PERIOD) -> None:
    """Checkpoint beside the requests from exactly one worker process.

    The ownership rule is the idle loop's: only the holder of the checkpoint
    lock checkpoints, and the other processes ask for the lock each period and
    take over once its holder is gone. Until then their request connections'
    backstop keeps the WAL bounded.
    """

    loop = asyncio.get_running_loop()
    try:
        while True:
            await asyncio.sleep(period)
            try:
                if not owner.held and not await loop.run_in_executor(
                        checkpointer.executor, lambda: owner.acquire(wait=False)):
                    continue
                job = loop.run_in_executor(checkpointer.executor, _step_and_report, checkpointer)
                try:
                    await asyncio.shield(job)
                except asyncio.CancelledError:
                    # The step already runs on its thread (the host cancels this
                    # loop on shutdown): let it finish and print its line before
                    # the cancellation takes the loop, so no checkpoint is unlogged.
                    try:
                        await job
                    except Exception as exc:  # a checkpoint must never take the app down
                        print(f"[local] wal_checkpoint_background=failed "
                              f"reason={type(exc).__name__}", flush=True)
                    raise
            except Exception as exc:  # a checkpoint must never take the app down
                print(f"[local] wal_checkpoint_background=failed reason={type(exc).__name__}", flush=True)
                continue
    finally:
        # The thread may still be inside a step: closing is queued behind it.
        checkpointer.executor.submit(checkpointer.close)
        checkpointer.executor.shutdown(wait=False)


def host_checkpoint_loop(db, connection, owner, *, idle_loop):
    """The checkpoint loop the Chat host runs for its database.

    A database with a WAL file checkpoints beside the requests; anything else
    (an in-memory database) keeps the idle loop it had.
    """

    checkpointer = BackgroundCheckpointer.for_connection(connection)
    if checkpointer is None:
        return idle_loop(db, owner)
    return run_background_checkpoint_loop(checkpointer, owner)
