"""#5881 follow-on — the D1 statement surface, backed by a local SQLite database.

Cloudflare hands `D1HistoryStore` a JS D1 binding: `prepare(sql).bind(*values)` and then
`await .run() / .first() / .all()`. The 컴2 PC queue runs the SAME store code against
this object, so claim, lease, nonce and consumption rules are not re-implemented in a
second place — the SQL and the guards stay the single authority they already are.

Only the methods the stores actually call are provided — `run`, `first`, `all`
for the queue lane and `batch` for the Chat stores that write through
`env.DB.batch()` — and `meta.changes` comes from `SELECT CHANGES()` on the same
connection because `_changed_rows` treats `0` as "this conditional write matched
nothing", which is how a losing concurrent writer never inherits another
writer's row (history.py:_changed_rows).

`all()` here answers a bare list, while Cloudflare's D1 answers a result object
carrying `results`; store-side reads normalize both through
`app.d1_rows.rows_from_result` rather than picking one shape locally.
"""
from __future__ import annotations

import logging

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
import re
import sqlite3
import threading
from time import perf_counter
from typing import Any

from . import sqlite_settings as sqlite_policy
from . import sqlite_write_phases as write_phases
from .request_timing import record_duration
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def _sql_operation_label(sql: str) -> str:
    """Return only a bounded statement/table label; never SQL text or parameters."""
    text = str(sql)
    operation = re.search(r'\b(SELECT|INSERT|UPDATE|DELETE|REPLACE)\b', text, re.IGNORECASE)
    if operation is None:
        return 'other'
    verb = operation.group(1).lower()
    table_pattern = {
        'select': r'\b(?:FROM|JOIN)\s+["`\[]?([A-Za-z_][A-Za-z0-9_]*)',
        'insert': r'\bINTO\s+["`\[]?([A-Za-z_][A-Za-z0-9_]*)',
        'replace': r'\bINTO\s+["`\[]?([A-Za-z_][A-Za-z0-9_]*)',
        'update': r'\bUPDATE\s+["`\[]?([A-Za-z_][A-Za-z0-9_]*)',
        'delete': r'\bFROM\s+["`\[]?([A-Za-z_][A-Za-z0-9_]*)',
    }[verb]
    table = re.search(table_pattern, text, re.IGNORECASE)
    if table is None:
        return verb
    return f'{verb}_{table.group(1).lower()}'


def _reportable_request_id() -> str | None:
    """The current request's id when a slow line may carry it, else None."""
    from .request_telemetry import current_request_id, is_safe_request_id
    request_id = current_request_id()
    return request_id if is_safe_request_id(request_id) else None


def _log_slow_sql(sql: str | None, duration_ms: float, *, query_ms: float | None = None,
                   reader_setup_ms: float | None = None, wait_ms: float | None = None,
                   phases: write_phases.WritePhases | None = None) -> None:
    # A write that queued behind another one in this process was slow for its
    # caller even when its own execution was short, so the wait counts too.
    label = _sql_operation_label(sql) if sql else getattr(phases, 'label', None)
    if duration_ms + (wait_ms or 0) < 50 or not label:
        return
    request_id = _reportable_request_id()
    if request_id is None:
        return
    components = ''
    if query_ms is not None and reader_setup_ms is not None:
        components = ' query_ms=%d reader_setup_ms=%d' % (
            int(round(query_ms)), int(round(reader_setup_ms)))
    if wait_ms is not None:
        components += ' wait_ms=%d' % int(round(wait_ms))
    if phases is not None:
        components += phases.detail()
    print('sqlite_slow_execute request_id=%s operation=%s duration_ms=%d%s' % (
        request_id, label, int(round(duration_ms)), components), flush=True)

__all__ = ["SqliteD1", "connect"]


def connect(path: str, *, factory: type[sqlite3.Connection] = sqlite3.Connection) -> sqlite3.Connection:
    """Open the queue database the way the lane needs it: WAL, autocommit, Row access."""

    connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False, factory=factory)
    connection.row_factory = sqlite3.Row
    # WAL + synchronous=NORMAL + a small autocheckpoint, decided once for every
    # connection this process opens (see app/sqlite_settings.py).
    sqlite_policy.configure_writer(connection)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


class _InlineOwner:
    async def _invoke(self, function, *, sql=None):
        return function()


class _Statement:
    def __init__(self, owner: "SqliteD1 | sqlite3.Connection", sql: str):
        # A bare connection is still accepted (older callers and tests build a statement
        # directly); it runs inline, without the binding's thread hop or lock.
        if isinstance(owner, sqlite3.Connection):
            self._owner = _InlineOwner()
            self._connection = owner
        else:
            self._owner = owner
            self._connection = owner.connection
        self._sql = sql
        self._values: tuple[Any, ...] = ()

    def bind(self, *values: Any) -> "_Statement":
        self._values = values
        return self

    def _execute(self, connection=None) -> list[dict[str, Any]]:
        cursor = (connection or self._connection).execute(self._sql, self._values)
        # A statement that produces rows has a description; the stores read those rows
        # back through run(), so a SELECT-shaped guard is answered, not swallowed.
        try:
            if cursor.description is None:
                return []
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def _one_result(self, connection=None) -> dict[str, Any]:
        connection = connection or self._connection
        rows = self._execute(connection)
        # Positional access: a caller-supplied connection may not use Row access.
        changes, last_row_id = connection.execute(
            "SELECT CHANGES(), LAST_INSERT_ROWID()"
        ).fetchone()
        return {
            "success": True,
            "meta": {
                "changes": changes,
                "rows_written": changes,
                "last_row_id": last_row_id,
            },
            "results": rows,
        }

    async def run(self) -> dict[str, Any]:
        return await self._owner._invoke(self._one_result, sql=self._sql)

    async def first(self) -> dict[str, Any] | None:
        def first_row(connection=None):
            rows = self._execute(connection)
            return rows[0] if rows else None
        return await self._owner._invoke(first_row, sql=self._sql)

    async def all(self) -> list[dict[str, Any]]:
        return await self._owner._invoke(self._execute, sql=self._sql)


_SELECT = re.compile(r"\A\s*SELECT\b", re.IGNORECASE)
_WRITE = re.compile(r"\A\s*(?:INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)


def _autocommits(connection) -> bool:
    """Whether each statement on this connection commits by itself.

    Every connection this host opens does (``isolation_level=None``). One that
    was opened otherwise has the sqlite3 module begin a transaction before a
    write and keep it open, which is not this module's to end.
    """

    mode = getattr(connection, "autocommit", None)
    if isinstance(mode, bool):
        return mode
    return connection.isolation_level is None
_CONNECTION_LOCAL = re.compile(
    r"\b(?:changes|total_changes|last_insert_rowid)\s*\(|\btemp\s*\.|\bsqlite_temp_(?:master|schema)\b",
    re.IGNORECASE,
)


def _independent_read(sql: str | None) -> bool:
    # first()/all() can execute UPDATE ... RETURNING. Route by conservative
    # SQL shape instead: WITH, PRAGMA, comments and unknown forms stay on the
    # writer, as do connection-local result/temporary-table queries.
    return isinstance(sql, str) and bool(_SELECT.match(sql)) and not _CONNECTION_LOCAL.search(sql)


class SqliteD1:
    """D1 surface with a serialized writer and optional independent WAL readers.

    The default keeps the existing single-connection contract. The CPython host
    may supply read_workers to reuse read-only connections on dedicated threads;
    every read gets a fresh committed snapshot, with no query/result cache.
    """

    #: 운영 호스트에서만 걸리는 문장 검사(``pc_store_guard``). 없으면 지금 그대로.
    statement_guard = None

    def __init__(self, connection: sqlite3.Connection, *, threaded: bool = False, read_workers: int = 0):
        if connection is None:
            raise ValueError("a SQLite connection is required")
        if type(read_workers) is not int or read_workers < 0:
            raise ValueError("SQLite read_workers must be a non-negative integer")
        if read_workers and not threaded:
            raise ValueError("SQLite read workers require threaded mode")
        self.connection = connection
        self._threaded = threaded
        self._lock = threading.RLock()
        self._read_local = threading.local()
        self._reader_connections = []
        self._reader_lock = threading.Lock()
        self._read_executor = None
        self.read_workers = read_workers
        # Wall-clock free timestamps (perf_counter) for the idle checkpoint.
        self._last_statement = perf_counter()
        # "Never checkpointed" is -inf on purpose: perf_counter starts near 0
        # on a freshly booted machine, so a 0.0 sentinel read as "checked
        # seconds ago" and skipped the first idle checkpoint (the CI flake in
        # test_sqlite_sync_normal_261103).
        self._last_checkpoint = float("-inf")
        # Baseline for "did another connection commit since the last look".
        self._data_version = connection.execute("PRAGMA data_version").fetchone()[0]
        # What the last transaction on the writer measured, for its slow line;
        # written and read under the lock. The database file is looked up on
        # first use ("" once it is known there is none to watch).
        self._phases = None
        self._watched_file = None
        if read_workers:
            path = next((row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"), "")
            if not path or connection.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                raise ValueError("SQLite read workers require a file-backed WAL database")
            self._read_uri = Path(path).resolve().as_uri() + "?mode=ro&cache=private"
            self._read_executor = ThreadPoolExecutor(max_workers=read_workers, thread_name_prefix="chat-sqlite-read")

    def _read_connection(self):
        """This thread's read-only connection, reopened if it sat idle.

        A pooled reader closes itself after ``READER_IDLE_SECONDS`` unused and
        the next read opens a fresh one. Closing happens on the owning thread,
        so no connection is ever closed from under a running statement.
        """

        entry = getattr(self._read_local, "entry", None)
        if entry is not None and perf_counter() - entry[1] > sqlite_policy.READER_IDLE_SECONDS:
            entry[0].close()
            with self._reader_lock:
                try:
                    self._reader_connections.remove(entry[0])
                except ValueError:
                    pass
            entry = None
        if entry is None:
            connection = sqlite3.connect(self._read_uri, uri=True, isolation_level=None, check_same_thread=False)
            connection.row_factory = sqlite3.Row
            sqlite_policy.configure_reader(connection)
            entry = [connection, perf_counter()]
            self._read_local.entry = entry
            self._read_local.connection = connection
            with self._reader_lock:
                self._reader_connections.append(connection)
        entry[1] = perf_counter()
        return entry[0]

    async def close_readers(self):
        """Drain this facade's readers; the caller still owns the writer."""
        executor, self._read_executor = self._read_executor, None
        if executor is None:
            return
        await asyncio.to_thread(executor.shutdown, wait=True)
        for connection in self._reader_connections:
            connection.close()
        self._reader_connections.clear()

    def _other_connection_committed(self) -> bool:
        """Whether another connection committed since this was last asked.

        ``PRAGMA data_version`` moves only for a commit made through a
        different connection (another worker process, a timer-run job), never
        for this connection's own writes or checkpoints. Call under the lock.
        """

        version = self.connection.execute("PRAGMA data_version").fetchone()[0]
        previous, self._data_version = self._data_version, version
        return version != previous

    async def checkpoint_if_idle(self, *, quiet_seconds: float = sqlite_policy.IDLE_QUIET_SECONDS,
                                 min_interval: float = sqlite_policy.IDLE_CHECKPOINT_SECONDS):
        """Truncate the WAL while the database is quiet.

        The WAL file only shrinks when a checkpoint runs with no reader holding
        an older snapshot, so this runs on a timer and never during traffic.
        Quiet covers every process sharing the file: this one ran no statement
        for ``quiet_seconds``, and no other connection committed since the
        previous call. A skipped run reports why; it never blocks a request.
        """

        def run():
            now = perf_counter()
            # Asked on every call, so "since the previous call" stays one timer
            # period wide whichever answer below ends this run.
            with self._lock:
                other_committed = self._other_connection_committed()
            if now - self._last_statement < quiet_seconds:
                return {"skipped": "recent_activity"}
            if other_committed:
                return {"skipped": "other_connection_committed"}
            if now - self._last_checkpoint < min_interval:
                return {"skipped": "checked_recently"}
            self._last_checkpoint = now

            with self._lock:
                # A TRUNCATE checkpoint that waits (for a reader, or for
                # another process's writer) keeps the write lock while it
                # waits, and every other process's writes stall behind it. So
                # it does not wait: blocked means busy=1 now, and the next
                # try comes after the usual interval.
                self.connection.execute("PRAGMA busy_timeout = 0")
                try:
                    busy, log, checkpointed = self.connection.execute(
                        "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                finally:
                    self.connection.execute(
                        "PRAGMA busy_timeout = %d" % sqlite_policy.BUSY_TIMEOUT_MS)
            return {"busy": busy, "log": log, "checkpointed": checkpointed}

        if self._threaded:
            return await asyncio.to_thread(run)
        return run()

    async def _invoke(self, function, *, sql=None):
        submitted = perf_counter()

        def timed(invoke):
            started = perf_counter()
            # Includes executor scheduling and writer-lock contention.
            # Slow diagnostics expose only the statement verb and table label; never SQL/data.
            waited = (started - submitted) * 1000
            record_duration("sqlite_wait", waited)
            self._phases = None
            try:
                return invoke()
            finally:
                finished = perf_counter()
                self._last_statement = finished
                duration_ms = (finished - started) * 1000
                record_duration("sqlite_execute", duration_ms)
                _log_slow_sql(sql, duration_ms, wait_ms=waited, phases=self._phases)

        def locked():
            with self._lock:
                if self._writes_alone(sql):
                    return timed(lambda: self._transaction(function))
                return timed(function)
        if self._read_executor is not None and _independent_read(sql):
            # A dedicated executor avoids filling the writer/default executor
            # with readers waiting for a pool slot. Each thread owns one RO
            # connection. Copy request context just as asyncio.to_thread does.
            def read_call():
                worker_started = perf_counter()
                record_duration("sqlite_wait", (worker_started - submitted) * 1000)
                setup_started = perf_counter()
                connection = self._read_connection()
                reader_setup_ms = (perf_counter() - setup_started) * 1000
                execute_started = perf_counter()
                try:
                    return function(connection)
                finally:
                    finished = perf_counter()
                    self._last_statement = finished
                    query_ms = (finished - execute_started) * 1000
                    duration_ms = reader_setup_ms + query_ms
                    record_duration("sqlite_execute", duration_ms)
                    _log_slow_sql(sql, duration_ms, query_ms=query_ms,
                                  reader_setup_ms=reader_setup_ms)
            context = copy_context()
            return await asyncio.get_running_loop().run_in_executor(
                self._read_executor, context.run, read_call)
        if self._threaded:
            return await asyncio.to_thread(locked)
        return locked()

    def prepare(self, sql: str) -> _Statement:
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("D1 prepare requires statement text")
        if self.statement_guard is not None:
            self.statement_guard(sql)
        return _Statement(self, sql)

    async def batch(self, statements: list["_Statement"]) -> list[dict[str, Any]]:
        """Run the statements as ONE atomic unit, like `env.DB.batch()`.

        Every statement must come from this binding's own `prepare()`; a foreign
        object is refused rather than silently executed on another connection.
        Per-statement `meta` mirrors `run()`, so a guarded `RETURNING` write
        reads its own row count and a losing conditional writer still sees
        `changes == 0`.
        """

        prepared = list(statements)
        for statement in prepared:
            if not isinstance(statement, _Statement) or statement._connection is not self.connection:
                raise TypeError("batch accepts only statements prepared on this binding")
        return await self._invoke(lambda: self._batch_sync(prepared))

    def _batch_sync(self, prepared: list["_Statement"]) -> list[dict[str, Any]]:
        return self._transaction(
            lambda: [statement._one_result() for statement in prepared],
            label="batch", statements=len(prepared),
            first=_sql_operation_label(prepared[0]._sql) if prepared else None)

    def _writes_alone(self, sql: str | None) -> bool:
        """A single write statement that no open transaction already holds.

        On an autocommit connection such a statement is its own transaction
        either way. Running it between an explicit BEGIN IMMEDIATE and COMMIT
        changes nothing it does and lets the lock wait, the statement and the
        commit be timed apart. A connection that opens transactions by itself
        is left to do so.
        """

        return (isinstance(sql, str) and bool(_WRITE.match(sql))
                and not self.connection.in_transaction and _autocommits(self.connection))

    def _file_stamp(self):
        try:
            if self._watched_file is None:
                self._watched_file = write_phases.wal_database_path(self.connection) or ""
            return write_phases.file_stamp(self._watched_file)
        except Exception as exc:  # a diagnostic look never fails the write it describes
            log_swallowed_failure(
                _LOG, event="d1_sqlite",
                stage="_file_stamp", exc=exc)
            return None

    def _transaction(self, body, *, label: str | None = None, statements: int | None = None,
                     first: str | None = None):
        """Run ``body`` as one transaction and keep where its time went.

        Call under the lock. The database file is only looked at when a slow
        line could be printed for this call, so a host that prints none pays
        nothing.
        """

        watched = _reportable_request_id() is not None
        phases = self._phases = write_phases.WritePhases(
            perf_counter(), label=label, statements=statements, first=first)
        # The connection is opened in autocommit mode, so the explicit
        # transaction is what makes the whole batch all-or-nothing. IMMEDIATE
        # takes the write lock before the first statement, so the batch waits
        # its turn behind another process's writer (busy_timeout). A plain
        # BEGIN that starts by reading does not wait: it fails at once when
        # another process commits before the batch reaches its first write.
        try:
            self.connection.execute("BEGIN IMMEDIATE")
        except BaseException:
            phases.ended = perf_counter()
            raise
        phases.began = perf_counter()
        try:
            result = body()
            phases.ran = perf_counter()
            if watched:
                phases.before = self._file_stamp()
            phases.committing = perf_counter()
            self.connection.execute("COMMIT")
        except BaseException:
            phases.ended = perf_counter()
            # Not `Exception`: a call cancelled at this point raises CancelledError, which
            # is a BaseException. Leaking it past the rollback leaves the BEGIN open on the
            # one connection the whole process shares, and every later write then fails for
            # the life of that process. The rollback itself must not replace the reason the
            # caller is unwinding, so its own failure is swallowed after the original raise.
            try:
                self.connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        phases.ended = perf_counter()
        if watched:
            phases.after = self._file_stamp()
        return result
