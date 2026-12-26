"""One line for a write of the queue's that took longer than a second, and where the time went.

2026-12-25: during a deploy one poll waited 68 seconds and the journal could not say whether the queue
was waiting for the disk or for a lock. The queue is one process that runs its statements inline, so a
slow write stops every PC's request; the next one should name its reason by itself.

* Measured on the connection, because the queue's own savepoints (staging a job, handing one to a
  helper) are written to the disk by a RELEASE that no statement helper sees.
* ``lock_ms`` is the wait for the write lock, ``statement_ms`` the statements, ``commit_ms`` the COMMIT or
  the RELEASE that ends the outermost savepoint. ``checkpoint=1`` says that SQLite copied the WAL back
  within that commit (the database file changed, see app/sqlite_write_phases.py).
* A savepoint takes the lock with its first write, so there (``tx=savepoint``) a wait for the lock is part
  of ``statement_ms``. ``tx=single`` is a statement that was its own transaction: all of it in ``statement_ms``.
* The line carries the statement's verb and table and the times: no text, value, account, PC or path.
* It changes nothing a write does. It goes out through logging, which never raises into the caller, so a
  journal that cannot be written cannot make a stored write look failed.
"""
from __future__ import annotations

import logging
import sqlite3
from time import perf_counter

from app.d1_sqlite import _sql_operation_label
from app.sqlite_write_phases import file_stamp, wal_database_path

__all__ = ["SLOW_WRITE_SECONDS", "TimedConnection"]

SLOW_WRITE_SECONDS = 1  # tier-limit-keep: 4 느린 쓰기를 기록하는 기준(쓰기를 막거나 자르지 않음)

_LOG = logging.getLogger("padiem_mesh_queue.slow_write")
_WRITES = frozenset({"INSERT", "UPDATE", "DELETE", "REPLACE"})
_COMMITS = frozenset({"COMMIT", "END", "RELEASE"})
_WORDS = _WRITES | _COMMITS | {"BEGIN", "SAVEPOINT", "ROLLBACK"}


class _Transaction:
    """What one transaction has waited for so far."""

    __slots__ = ("kind", "lock", "statement", "commit", "slowest", "label", "checkpoint", "failed")

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.lock = self.statement = self.commit = self.slowest = 0.0
        self.label = "none"
        self.checkpoint = self.failed = False


class TimedConnection(sqlite3.Connection):
    """The queue's one connection; ``execute`` is timed for writes and is otherwise sqlite3's own."""

    _transaction: _Transaction | None = None
    _database: str | None = None

    def execute(self, sql, *values):
        word = sql.lstrip()[:9].split(None, 1)[0].upper().rstrip(";") if sql.strip() else ""  # tier-limit-keep: 4 SQL 첫 낱말만 읽음(실행하는 문장은 자르지 않음)
        if word not in _WORDS:
            return super().execute(sql, *values)
        running = self._transaction
        if running is None:
            running = self._transaction = _Transaction(
                {"BEGIN": "begin", "SAVEPOINT": "savepoint"}.get(word, "single"))
        before = self._stamp() if word in _COMMITS or running.kind == "single" else None
        started = perf_counter()
        try:
            return super().execute(sql, *values)
        except BaseException:
            running.failed = True
            raise
        finally:
            self._count(running, word, sql, perf_counter() - started, before)

    def _stamp(self):
        if self._database is None:
            self._database = wal_database_path(self) or ""
        return file_stamp(self._database)

    def _count(self, running: _Transaction, word: str, sql: str, took: float, before) -> None:
        if word == "BEGIN":
            running.lock += took
        elif word in _COMMITS or word == "ROLLBACK":
            running.commit += took
        else:
            running.statement += took
            if took >= running.slowest and word in _WRITES:
                running.slowest, running.label = took, _sql_operation_label(sql)
        if self.in_transaction:
            return
        self._transaction = None
        total = running.lock + running.statement + running.commit
        if total < SLOW_WRITE_SECONDS:
            return
        running.checkpoint = before is not None and self._stamp() != before
        _LOG.warning(
            "queue_slow_write operation=%s tx=%s total_ms=%d lock_ms=%d statement_ms=%d commit_ms=%d "
            "checkpoint=%d failed=%d", running.label, running.kind, round(total * 1000),
            round(running.lock * 1000), round(running.statement * 1000), round(running.commit * 1000),
            running.checkpoint, running.failed)
