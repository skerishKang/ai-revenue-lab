"""Retention for what the external AI connector leaves in this database (#9315).

Almost all of the growth of this database is connector PC work: the tool-call
conversations the connector opens (one per account, token and day), the PC
results stored in them with their full originals, and one call record per tool
call. 대표 결정(2026-12-02): during development these are kept for a period the
server names and then deleted. A conversation a person held on the Chat screen
is never a target.

Three periods, each a whole number of days in the host environment. An absent,
empty or non-positive value means that kind is not deleted, so nothing here
runs until an operator names a period:

* ``PADIEM_CHAT_CONNECTOR_CONVERSATION_RETENTION_DAYS`` - a connector
  conversation: its messages, the text of its run rows, the row itself and its
  stored originals. An emptied run row stays, as after a member's own permanent
  delete (``app.purged_conversation_text``): it carries the mark that has the PC
  queue empty its records too (``app.purged_conversation_pc_records``).
* ``PADIEM_CHAT_CONNECTOR_ORIGINAL_RETENTION_DAYS`` - only the stored full
  originals of a connector conversation. Its rows stay, as the bounded previews
  the browser already shows.
* ``PADIEM_CHAT_CONNECTOR_CALL_RECORD_RETENTION_DAYS`` - connector call records
  (``padiem_mcp_audit``). Recording stays on; only old rows go.

**Whose conversation it is** is read from rows, never from the title alone. A
conversation is the connector's when its title starts with a connector prefix,
it has at least one run, every one of its runs was staged by the connector
gateway, and every user turn in it is the gateway's own request label. A
person's conversation renamed to look like one has no such runs, or has a turn
a person typed, and is left alone.

**When it is over** is counted from its last activity: the row's own
``updated_at``, its newest message and the newest change to any of its runs
must all be older than the period. A conversation the owner deleted is not
touched here (it keeps its own 30-day pass, ``app.conversation_purge``), nor
is one a person pinned or filed in a project.

**An unfinished run keeps its conversation.** The store that owns the PC
dispatch rows is asked which of the owner's dispatches are unfinished
(``app.history_mesh_in_flight``). When it cannot answer, the run row decides:
any run still ``pending`` or ``running`` keeps the conversation. A call
record that is the receipt of an unfinished job is kept the same way, and
every receipt is kept when the store cannot answer.

**Writes are short.** Rows are read first, then deleted in transactions of at
most ``_ROWS_PER_WRITE`` rows, and each delete statement re-checks the
conditions above, so activity that arrives after the read stops the rest. The
run rows of one conversation are emptied in the transaction that removes its row. The
stored originals are removed only after the rows are committed, as in
``app.conversation_purge``. One run works for at most
``_RUN_BUDGET_SECONDS`` and leaves the rest to the next daily run.

The database file is not compacted here. Deleted pages are reused by later
writes; shrinking the file is a separate, one-time operator step.

A result names counts only: never an id, a title or content.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from .history_constants import CONNECTOR_REQUEST_PREFIX, CONNECTOR_RUN_TITLE_PREFIX
from .history_conversation_page import TOOL_CONVERSATION_PREFIXES
from .history_ids import validate_conversation_id
from .history_mesh_in_flight import IN_FLIGHT_METHOD, owner_in_flight
from .local_cron import _entry_mode
from .pc_store_guard import install_pc_store_guard, production_host
from .purged_conversation_pc_records import clear_purged_pc_records
from .purged_conversation_text import leftover_text_statements
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

STATUS_PREFIX = "CHAT_CONNECTOR_RETENTION="

CONVERSATION_DAYS_ENV = "PADIEM_CHAT_CONNECTOR_CONVERSATION_RETENTION_DAYS"
ORIGINAL_DAYS_ENV = "PADIEM_CHAT_CONNECTOR_ORIGINAL_RETENTION_DAYS"
CALL_RECORD_DAYS_ENV = "PADIEM_CHAT_CONNECTOR_CALL_RECORD_RETENTION_DAYS"
#: The switch that stops the whole retention timer also stops this pass.
DISABLED_ENV = "PADIEM_CHAT_RETENTION_PURGE_DISABLED"

#: Rows one transaction may delete. A stored PC result is a few kilobytes, so
#: this keeps one write to about a megabyte and the writer lock to one commit.
_ROWS_PER_WRITE = 400
#: Conversations read per page while looking for ones that are over.
_PAGE_ROWS = 200
#: One daily run works here for at most this long; the rest waits for the next
#: run. The daily unit also has to cover the passes before this one.
_RUN_BUDGET_SECONDS = 120.0  # tier-limit-keep: 3 the daily unit's start timeout is shared with the earlier passes

_FULL_KEY_PREFIX = "claw-model-context/v1/"
_LIST_PAGE_KEYS = 1000
_LIST_ROUNDS = 50
_UNFINISHED_ROW_SQL = "r.status IN ('pending','running')"


@dataclass(frozen=True)
class Periods:
    """The three decided periods in days. ``None`` is "not set": never deleted."""

    conversations: int | None = None
    originals: int | None = None
    call_records: int | None = None

    @property
    def any(self) -> bool:
        return not (self.conversations is None and self.originals is None
                    and self.call_records is None)


def _days(raw: Any) -> int | None:
    text = str(raw or "").strip()
    if not text.isdecimal():
        return None
    value = int(text)
    return value if value >= 1 else None


def periods_from_env(env: Any = None) -> Periods:
    source = os.environ if env is None else env
    return Periods(
        conversations=_days(source.get(CONVERSATION_DAYS_ENV)),
        originals=_days(source.get(ORIGINAL_DAYS_ENV)),
        call_records=_days(source.get(CALL_RECORD_DAYS_ENV)),
    )


@dataclass(frozen=True)
class Flight:
    """One owner's unfinished PC dispatches, as the store that owns them reported."""

    run_ids: frozenset[str]
    receipts: frozenset[str]


def flight_from_answer(answer: Any) -> Flight | None:
    """The answer as a set of runs and job receipts, or None when it cannot be relied on."""
    if not isinstance(answer, dict) or answer.get("complete") is not True:
        return None
    rows = answer.get("dispatches")
    if not isinstance(rows, list):
        return None
    run_ids: set[str] = set()
    receipts: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        run_id, dispatch_id = row.get("run_id"), row.get("dispatch_id")
        if (not isinstance(run_id, str) or not run_id
                or not isinstance(dispatch_id, str) or not dispatch_id):
            return None
        run_ids.add(run_id)
        # The call record keeps only this digest of the job it started.
        receipts.add(hashlib.sha256(dispatch_id.encode("utf-8")).hexdigest())
    return Flight(frozenset(run_ids), frozenset(receipts))


InFlightReader = Callable[[str], Awaitable[Any]]


def queue_in_flight_reader(client: Any) -> InFlightReader:
    """Ask the queue service, which owns the dispatch rows on a host switched to it."""

    async def read(user_id: str) -> Any:
        return await client.call(IN_FLIGHT_METHOD, user_id=user_id)

    return read


def local_in_flight_reader(binding: Any) -> InFlightReader:
    """Read this database's own dispatch rows, on a host that keeps them here."""

    async def read(user_id: str) -> Any:
        return await owner_in_flight(lambda sql, *values: _all(binding, sql, *values), user_id)

    return read


class _Flights:
    """One question per owner per run. Any failure is "not known", never "nothing"."""

    def __init__(self, reader: InFlightReader | None):
        self._reader = reader
        self._known: dict[str, Flight | None] = {}

    async def of(self, user_id: str) -> Flight | None:
        if user_id not in self._known:
            answer = None
            if self._reader is not None:
                try:
                    answer = await self._reader(user_id)
                except Exception:
                    answer = None
            self._known[user_id] = flight_from_answer(answer)
        return self._known[user_id]

    @property
    def unknown(self) -> int:
        return sum(1 for flight in self._known.values() if flight is None)


def _cutoff(now: datetime, days: int) -> str:
    # The same fixed-width UTC text the stores write, so a text comparison is
    # an order comparison.
    deadline = now.astimezone(timezone.utc) - timedelta(days=days)
    return deadline.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _rows(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, dict):
        rows = result.get("results")
        return list(rows) if isinstance(rows, list) else []
    return list(result or [])


async def _all(binding: Any, sql: str, *values: Any) -> list[dict[str, Any]]:
    return _rows(await binding.prepare(sql).bind(*values).all())


async def _first(binding: Any, sql: str, *values: Any) -> dict[str, Any] | None:
    row = await binding.prepare(sql).bind(*values).first()
    return dict(row) if row is not None else None


def _changes(outcome: Any) -> int:
    if not isinstance(outcome, dict):
        return 0
    changes = (outcome.get("meta") or {}).get("changes")
    return int(changes) if changes is not None else 0


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    return [items[start:start + size] for start in range(0, len(items), size)]


async def _maybe(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _title_tests() -> tuple[str, list[str]]:
    tests = " OR ".join(
        f"substr(c.title,1,{len(prefix)})=?" for prefix in TOOL_CONVERSATION_PREFIXES)
    return f"({tests})", list(TOOL_CONVERSATION_PREFIXES)


def _quiet(cutoff: str) -> tuple[str, list[Any]]:
    """Conditions on conversation ``c``: a connector title, not kept by a person, idle since the cutoff.

    The owner's own delete mark is not here: every read of the table states it
    itself, where the row is selected.
    """
    tests, prefixes = _title_tests()
    sql = (
        "c.pinned=0 AND c.project_id IS NULL "
        # `>= '1000-01-01'` keeps a row whose age cannot be read.
        f"AND c.updated_at>='1000-01-01' AND c.updated_at<? AND {tests} "
        "AND COALESCE((SELECT m.created_at FROM messages AS m WHERE m.conversation_id=c.id "
        "ORDER BY m.sequence_number DESC LIMIT 1),'')<? "
        "AND NOT EXISTS (SELECT 1 FROM claw_run_history AS r "
        "WHERE r.user_id=c.user_id AND r.conversation_id=c.id AND r.updated_at>=?)"
    )
    return sql, [cutoff, *prefixes, cutoff, cutoff]


def _unfinished(flight: Flight | None) -> tuple[str, list[Any]]:
    """Which run ``r`` counts as unfinished: the owning store's word, else the run row's."""
    if flight is None:
        return _UNFINISHED_ROW_SQL, []
    return "r.run_id IN (SELECT value FROM json_each(?))", [json.dumps(sorted(flight.run_ids))]


def _held(flight: Flight | None) -> tuple[str, list[Any]]:
    unfinished, values = _unfinished(flight)
    return (
        "EXISTS (SELECT 1 FROM claw_run_history AS r "
        f"WHERE r.user_id=c.user_id AND r.conversation_id=c.id AND {unfinished})"
    ), values


def _guard(conversation_id: str, cutoff: str, flight: Flight | None) -> tuple[str, list[Any]]:
    """The whole decision as one predicate, so every delete statement re-checks it."""
    quiet, quiet_values = _quiet(cutoff)
    held, held_values = _held(flight)
    sql = (
        "EXISTS (SELECT 1 FROM conversations AS c "
        f"WHERE c.id=? AND c.deleted_at IS NULL AND {quiet} AND NOT {held})"
    )
    return sql, [conversation_id, *quiet_values, *held_values]


async def _candidates(binding: Any, cutoff: str, after: tuple[str, str]) -> list[dict[str, Any]]:
    tests, prefixes = _title_tests()
    return await _all(
        binding,
        "SELECT c.id AS id, c.user_id AS user_id, c.updated_at AS updated_at "
        "FROM conversations AS c "
        "WHERE c.deleted_at IS NULL AND c.pinned=0 AND c.project_id IS NULL "
        f"AND c.updated_at>='1000-01-01' AND c.updated_at<? AND {tests} "
        "AND (c.updated_at>? OR (c.updated_at=? AND c.id>?)) "
        "ORDER BY c.updated_at ASC, c.id ASC LIMIT ?",
        cutoff, *prefixes, after[0], after[0], after[1], _PAGE_ROWS,
    )


async def _state(binding: Any, conversation_id: str, cutoff: str,
                 flight: Flight | None) -> tuple[bool, bool]:
    """(idle since the cutoff, kept by an unfinished run) for one conversation."""
    quiet, quiet_values = _quiet(cutoff)
    held, held_values = _held(flight)
    row = await _first(
        binding,
        f"SELECT CASE WHEN {quiet} THEN 1 ELSE 0 END AS quiet, "
        f"CASE WHEN {held} THEN 1 ELSE 0 END AS held "
        "FROM conversations AS c WHERE c.id=? AND c.deleted_at IS NULL",
        *quiet_values, *held_values, conversation_id,
    )
    return bool(row and row.get("quiet")), bool(row and row.get("held"))


async def _made_by_connector(binding: Any, conversation_id: str, user_id: str) -> bool:
    """Whether the rows themselves show the connector made this conversation."""
    row = await _first(
        binding,
        "SELECT "
        "EXISTS (SELECT 1 FROM claw_run_history AS r "
        "WHERE r.user_id=? AND r.conversation_id=?) AS has_run, "
        "EXISTS (SELECT 1 FROM claw_run_history AS r WHERE r.user_id=? AND r.conversation_id=? "
        f"AND COALESCE(substr(r.title,1,{len(CONNECTOR_RUN_TITLE_PREFIX)}),'')<>?) AS other_run, "
        "EXISTS (SELECT 1 FROM messages AS m WHERE m.conversation_id=? AND m.role='user' "
        f"AND COALESCE(substr(m.content,1,{len(CONNECTOR_REQUEST_PREFIX)}),'')<>?) AS other_turn",
        user_id, conversation_id,
        user_id, conversation_id, CONNECTOR_RUN_TITLE_PREFIX,
        conversation_id, CONNECTOR_REQUEST_PREFIX,
    )
    return bool(row and row.get("has_run") and not row.get("other_run")
                and not row.get("other_turn"))


def _original_prefix(conversation_id: str) -> str | None:
    try:
        valid = validate_conversation_id(conversation_id)
    except ValueError:
        return None
    return f"{_FULL_KEY_PREFIX}{valid}/" if valid else None


async def _original_page(
    bucket: Any, prefix: str, cursor: str | None = None,
) -> tuple[list[str], str | None]:
    """One page of keys under ``prefix`` and the cursor of the next page, if there is one."""
    options: dict[str, Any] = {"prefix": prefix, "limit": _LIST_PAGE_KEYS}
    if cursor:
        options["cursor"] = cursor
    listing = await _maybe(bucket.list(options))
    keys = [getattr(item, "key", None) for item in getattr(listing, "objects", None) or []]
    following = getattr(listing, "cursor", None) if getattr(listing, "truncated", False) else None
    return ([key for key in keys if isinstance(key, str) and key.startswith(prefix)],
            following if isinstance(following, str) and following else None)


async def _original_keys(bucket: Any, conversation_id: str) -> list[str]:
    """One page of the stored originals of one conversation."""
    prefix = _original_prefix(conversation_id)
    if bucket is None or prefix is None:
        return []
    return (await _original_page(bucket, prefix))[0]


async def _count_originals(bucket: Any, conversation_id: str) -> int:
    """How many stored originals ``_drop_originals`` would delete, for a dry run.

    The delete lists the first page again after each page it removes, for at
    most ``_LIST_ROUNDS`` pages. Nothing is removed here, so the count walks the
    same pages forward by cursor instead, with the same bound.
    """
    prefix = _original_prefix(conversation_id)
    if bucket is None or prefix is None:
        return 0
    counted, cursor = 0, None
    for _ in range(_LIST_ROUNDS):
        keys, cursor = await _original_page(bucket, prefix, cursor)
        counted += len(keys)
        if cursor is None:
            break
    return counted


async def _drop_originals(bucket: Any, conversation_id: str) -> tuple[int, int]:
    """Delete one conversation's stored originals; return (dropped, failed).

    A failed delete leaves the object in place for the next cleanup pass and is
    counted separately instead of as a deletion.
    """
    prefix = _original_prefix(conversation_id)
    dropped = 0
    failed = 0
    failed_keys: set[str] = set()
    try:
        for _ in range(_LIST_ROUNDS):
            removed = 0
            for key in await _original_keys(bucket, conversation_id):
                if key in failed_keys:
                    continue
                try:
                    await _maybe(bucket.delete(key))
                    removed += 1
                except Exception as exc:
                    failed += 1
                    failed_keys.add(key)
                    log_swallowed_failure(
                        _LOG, event="connector_retention", stage="drop_originals", exc=exc)
            dropped += removed
            if not removed:
                break
        tidy = getattr(bucket, "remove_empty_prefix", None)
        if callable(tidy) and prefix is not None:
            await _maybe(tidy(prefix))
    except Exception as exc:
        # The rows are already decided; storage trouble never fails the pass.
        log_swallowed_failure(
            _LOG, event="connector_retention", stage="drop_originals", exc=exc)
    return dropped, failed


class _Writes:
    """Delete statements gathered into transactions of at most ``_ROWS_PER_WRITE`` rows."""

    def __init__(self, binding: Any):
        self._binding = binding
        self._pending: list[tuple[Any, Callable[[int], None]]] = []
        self._room = _ROWS_PER_WRITE

    async def add(self, statements: list[tuple[str, list[Any], Callable[[int], None]]],
                  rows: int) -> None:
        """Queue statements that must commit together; ``rows`` is how many they may delete."""
        if self._pending and rows > self._room:
            await self.flush()
        for sql, values, done in statements:
            self._pending.append((self._binding.prepare(sql).bind(*values), done))
        self._room -= rows

    async def flush(self) -> None:
        pending, self._pending = self._pending, []
        self._room = _ROWS_PER_WRITE
        if not pending:
            return
        outcomes = await self._binding.batch([statement for statement, _ in pending])
        for (_, done), outcome in zip(pending, outcomes):
            done(_changes(outcome))


def _counter(counts: dict[str, int], key: str) -> Callable[[int], None]:
    def add(changed: int) -> None:
        counts[key] += changed

    return add


_IN_LIST = "(SELECT value FROM json_each(?))"

#: The two deletes of one conversation, in the order they run. Each one is
#: completed with the guard, so each re-checks the whole decision. The row goes
#: last and only once no message is left under it.
_DELETE_MESSAGES_SQL = f"DELETE FROM messages WHERE conversation_id=? AND id IN {_IN_LIST} AND "
_DELETE_ROW_SQL = (
    "DELETE FROM conversations WHERE id=? "
    "AND NOT EXISTS (SELECT 1 FROM messages WHERE conversation_id=?) AND "
)


async def _queue_conversation(
    binding: Any, writes: _Writes, *, conversation_id: str, user_id: str, cutoff: str,
    flight: Flight | None, counts: dict[str, int], emptied: list[str],
    out_of_time: Callable[[], bool],
) -> bool:
    """Queue the deletes of one conversation, oldest messages first. False: out of time."""
    guard, guard_values = _guard(conversation_id, cutoff, flight)
    message_ids = [row["id"] for row in await _all(
        binding, "SELECT id FROM messages WHERE conversation_id=? ORDER BY sequence_number ASC",
        conversation_id)]
    for chunk in _chunks(message_ids, _ROWS_PER_WRITE):
        if out_of_time():
            return False
        await writes.add([(
            _DELETE_MESSAGES_SQL + guard,
            [conversation_id, json.dumps(chunk), *guard_values], _counter(counts, "messages"),
        )], len(chunk))
    found = await _first(
        binding, "SELECT COUNT(*) AS n FROM claw_run_history WHERE user_id=? AND conversation_id=?",
        user_id, conversation_id)
    runs = int((found or {}).get("n") or 0)

    def row_deleted(changed: int) -> None:
        if changed:
            counts["conversations"] += changed
            counts["runs"] += runs
            emptied.append(conversation_id)

    # The row and what it leaves in other tables commit together, the row first:
    # the rest runs only for a conversation whose row is gone, and until then its
    # runs still show whose it was.
    await writes.add([
        (_DELETE_ROW_SQL + guard, [conversation_id, conversation_id, *guard_values], row_deleted),
        *((sql, list(values), lambda _changed: None) for sql, values in
          await leftover_text_statements(binding, user_id, [conversation_id])),
    ], runs + 1)
    return True


async def _shed_conversations(
    binding: Any, *, cutoff: str, flights: _Flights, bucket: Any, dry_run: bool,
    out_of_time: Callable[[], bool], counts: dict[str, int],
    held: set[str], foreign: set[str], previewed: set[str],
) -> None:
    writes = _Writes(binding)
    emptied: list[str] = []

    async def drop_emptied() -> None:
        while emptied:
            dropped, failed = await _drop_originals(bucket, emptied.pop())
            counts["originals"] += dropped
            counts["failed_originals"] += failed

    after = ("", "")
    try:
        while True:
            page = await _candidates(binding, cutoff, after)
            for row in page:
                conversation_id, user_id = str(row["id"]), str(row["user_id"])
                after = (str(row["updated_at"]), conversation_id)
                if out_of_time():
                    counts["left"] = 1
                    return
                flight = await flights.of(user_id)
                quiet, kept = await _state(binding, conversation_id, cutoff, flight)
                if not quiet:
                    continue
                if kept:
                    held.add(conversation_id)
                    continue
                if not await _made_by_connector(binding, conversation_id, user_id):
                    foreign.add(conversation_id)
                    continue
                if dry_run:
                    counts["conversations"] += 1
                    previewed.add(conversation_id)
                    for key, table, scope, values in (
                        ("messages", "messages", "conversation_id=?", (conversation_id,)),
                        ("runs", "claw_run_history", "user_id=? AND conversation_id=?",
                         (user_id, conversation_id)),
                    ):
                        found = await _first(
                            binding, f"SELECT COUNT(*) AS n FROM {table} WHERE {scope}", *values)
                        counts[key] += int((found or {}).get("n") or 0)
                    counts["originals"] += await _count_originals(bucket, conversation_id)
                    continue
                if not await _queue_conversation(
                        binding, writes, conversation_id=conversation_id, user_id=user_id,
                        cutoff=cutoff, flight=flight, counts=counts, emptied=emptied,
                        out_of_time=out_of_time):
                    counts["left"] = 1
                    return
                await drop_emptied()
            if len(page) < _PAGE_ROWS:
                return
    finally:
        await writes.flush()
        await drop_emptied()


async def _shed_originals(
    binding: Any, *, cutoff: str, flights: _Flights, bucket: Any, dry_run: bool,
    out_of_time: Callable[[], bool], counts: dict[str, int],
    held: set[str], foreign: set[str], previewed: set[str],
) -> None:
    after = ("", "")
    while True:
        page = await _candidates(binding, cutoff, after)
        for row in page:
            conversation_id, user_id = str(row["id"]), str(row["user_id"])
            after = (str(row["updated_at"]), conversation_id)
            if out_of_time():
                counts["left"] = 1
                return
            if conversation_id in previewed:
                # A dry run already counted these with the conversation it would delete.
                continue
            keys = await _original_keys(bucket, conversation_id)
            if not keys:
                continue
            flight = await flights.of(user_id)
            quiet, kept = await _state(binding, conversation_id, cutoff, flight)
            if not quiet:
                continue
            if kept:
                held.add(conversation_id)
                continue
            if not await _made_by_connector(binding, conversation_id, user_id):
                foreign.add(conversation_id)
                continue
            if dry_run:
                counts["originals"] += await _count_originals(bucket, conversation_id)
            else:
                dropped, failed = await _drop_originals(bucket, conversation_id)
                counts["originals"] += dropped
                counts["failed_originals"] += failed
        if len(page) < _PAGE_ROWS:
            return


def _behind_on_migrations(exc: Exception) -> bool:
    text = str(exc)
    return "no such table" in text or "no such column" in text


async def _shed_call_records(
    binding: Any, *, cutoff: str, flights: _Flights, dry_run: bool,
    out_of_time: Callable[[], bool], counts: dict[str, int],
) -> None:
    after = 0
    while True:
        if out_of_time():
            counts["left"] = 1
            return
        try:
            # Read first, without the writer lock; the delete below names rows.
            page = await _all(
                binding,
                "SELECT rowid AS rid, user_id, job_receipt_sha256 AS receipt "
                "FROM padiem_mcp_audit WHERE rowid>? "
                "AND created_at>='1000-01-01' AND created_at<? ORDER BY rowid ASC LIMIT ?",
                after, cutoff, _ROWS_PER_WRITE,
            )
        except Exception as exc:
            if _behind_on_migrations(exc):
                return
            raise
        if not page:
            return
        after = int(page[-1]["rid"])
        doomed: list[int] = []
        for row in page:
            receipt = row.get("receipt")
            if receipt:
                # A receipt is how its token reads the job it started.
                flight = await flights.of(str(row.get("user_id") or ""))
                if flight is None or receipt in flight.receipts:
                    counts["kept_receipts"] += 1
                    continue
            doomed.append(int(row["rid"]))
        if not doomed:
            continue
        if dry_run:
            counts["call_records"] += len(doomed)
            continue
        outcome = await binding.prepare(
            f"DELETE FROM padiem_mcp_audit WHERE rowid IN {_IN_LIST} "
            "AND created_at>='1000-01-01' AND created_at<?"
        ).bind(json.dumps(doomed), cutoff).run()
        counts["call_records"] += _changes(outcome)


def _empty_counts() -> dict[str, int]:
    return {
        "conversations": 0, "messages": 0, "runs": 0, "originals": 0, "call_records": 0,
        "failed_originals": 0,
        "kept_unfinished": 0, "kept_not_connector": 0, "kept_receipts": 0,
        "owners_unknown": 0, "left": 0,
    }


async def purge_connector_retention(
    binding: Any,
    *,
    periods: Periods,
    in_flight: InFlightReader | None,
    bucket: Any = None,
    dry_run: bool = False,
    now: datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
    budget_seconds: float = _RUN_BUDGET_SECONDS,
) -> dict[str, int]:
    """One bounded pass over the kinds a period is set for. Returns counts only.

    ``in_flight`` answers for one owner with what
    ``app.history_mesh_in_flight.owner_in_flight`` returns. ``left`` is 1 when the
    time ran out before everything that is over was deleted.
    """
    counts = _empty_counts()
    if not periods.any:
        return counts
    moment = now or datetime.now(timezone.utc)
    deadline = clock() + budget_seconds

    def out_of_time() -> bool:
        return clock() >= deadline

    flights = _Flights(in_flight)
    held: set[str] = set()
    foreign: set[str] = set()
    previewed: set[str] = set()
    try:
        if periods.conversations is not None:
            await _shed_conversations(
                binding, cutoff=_cutoff(moment, periods.conversations), flights=flights,
                bucket=bucket, dry_run=dry_run, out_of_time=out_of_time, counts=counts,
                held=held, foreign=foreign, previewed=previewed)
        if periods.originals is not None:
            await _shed_originals(
                binding, cutoff=_cutoff(moment, periods.originals), flights=flights,
                bucket=bucket, dry_run=dry_run, out_of_time=out_of_time, counts=counts,
                held=held, foreign=foreign, previewed=previewed)
        if periods.call_records is not None:
            await _shed_call_records(
                binding, cutoff=_cutoff(moment, periods.call_records), flights=flights,
                dry_run=dry_run, out_of_time=out_of_time, counts=counts)
    finally:
        counts["kept_unfinished"] = len(held)
        counts["kept_not_connector"] = len(foreign)
        counts["owners_unknown"] = flights.unknown
    return counts


async def purge_under_lock(connection: sqlite3.Connection, **arguments: Any) -> dict[str, int] | None:
    """One pass on this database file, or None while another process is making one.

    A dry run only reads, so it neither takes the lock nor waits for it.
    """
    from .d1_sqlite import SqliteD1
    from .local_bootstrap import connector_retention_lock

    binding = SqliteD1(connection)
    install_pc_store_guard(binding, os.environ)
    if arguments.get("dry_run"):
        return await purge_connector_retention(binding, **arguments)
    lock = connector_retention_lock(connection)
    if not lock.acquire(wait=False):
        return None
    try:
        return await purge_connector_retention(binding, **arguments)
    finally:
        lock.release()


def _host_in_flight_reader(binding: Any) -> tuple[InFlightReader | None, Any]:
    """Who answers for dispatch rows on this host, and the client to close afterwards."""
    try:
        from .local_cpython import _queue_env
        from .queue_store_proxy import build_queue_client

        client = build_queue_client(_queue_env())
    except Exception as exc:
        # A queue this run cannot reach is "not known": the run rows decide.
        log_swallowed_failure(
            _LOG, event="connector_retention", stage="host_in_flight_reader", exc=exc)
        return None, None
    if client is None:
        if production_host(os.environ):
            # 운영의 PC 작업 기록은 큐에만 있다. Chat DB 의 빈 표를 읽으면 "진행 중 없음"
            # 이 되어 끝나지 않은 대화를 지우므로, 모른다고 답해 실행 기록이 정하게 한다.
            _LOG.warning("connector_retention pc_queue_not_switched in_flight=unknown")
            return None, None
        return local_in_flight_reader(binding), None
    return queue_in_flight_reader(client), client


async def _run_once_async(periods: Periods, *, dry_run: bool) -> str:
    from .d1_sqlite import SqliteD1, connect
    from .local_cpython import local_data_dir
    from .local_r2 import ThreadedLocalDiskR2

    data_dir = local_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    connection = connect(str(data_dir / "chat.sqlite3"))
    client = None
    try:
        reader, client = _host_in_flight_reader(SqliteD1(connection))
        counts = await purge_under_lock(
            connection, periods=periods, in_flight=reader,
            bucket=ThreadedLocalDiskR2(data_dir / "objects"), dry_run=dry_run,
        )
        if counts is not None and client is not None and periods.conversations and not dry_run:
            # The daily purge asks the queue before this pass runs. Asking again here
            # empties tonight what this pass marked; what is left waits for tomorrow's.
            try:
                await clear_purged_pc_records(SqliteD1(connection), client)
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="connector_retention", stage="purged_pc_records", exc=exc)
        if counts is not None and client is not None and periods.call_records and not dry_run:
            # #106: a search nobody finished or stopped leaves one queue row; the call-record period ends it.
            try:
                await client.call("forget_stale_searches",
                                  before=_cutoff(datetime.now(timezone.utc), periods.call_records))
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="connector_retention",
                    stage="run_once_async", exc=exc)
                # an older queue has no such method; the next daily run tries again
    finally:
        closer = getattr(client, "aclose", None)
        if callable(closer):
            try:
                await closer()
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="connector_retention",
                    stage="run_once_async", exc=exc)
        connection.close()
    if counts is None:
        return STATUS_PREFIX + "SKIPPED reason=another_run_active"
    detail = json.dumps({
        **counts,
        "conversation_days": periods.conversations or 0,
        "original_days": periods.originals or 0,
        "call_record_days": periods.call_records or 0,
    }, sort_keys=True, separators=(",", ":"))
    return f"{STATUS_PREFIX}{'dry_run' if dry_run else 'ok'} detail={detail}"


def run_once(environ: Any = None, *, dry_run: bool = False) -> str | None:
    """One pass and its status line, or None when no period is set.

    None is the default state: the daily run then prints and does exactly what
    it did before this pass existed.
    """
    env = os.environ if environ is None else environ
    periods = periods_from_env(env)
    if not periods.any:
        return None
    try:
        _entry_mode(env)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="connector_retention", stage="run_once", exc=exc)
        return STATUS_PREFIX + "SKIPPED reason=cpython_host_entry_required"
    if str(env.get(DISABLED_ENV) or "").strip().lower() in {"1", "true", "yes"}:
        return STATUS_PREFIX + "SKIPPED reason=disabled_by_env"
    try:
        return asyncio.run(_run_once_async(periods, dry_run=dry_run))
    except sqlite3.OperationalError:
        return STATUS_PREFIX + "STORAGE_ERROR reason=database_unavailable"
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="connector_retention", stage="run_once", exc=exc)
        return STATUS_PREFIX + "ERROR reason=connector_retention_failed"


def exit_code(status: str | None) -> int:
    """The timer reads the exit status: a failed pass must not read as success."""
    if status is None or status.startswith(STATUS_PREFIX + "ok ") or status.startswith(
            STATUS_PREFIX + "dry_run ") or status.startswith(
            STATUS_PREFIX + "SKIPPED reason=another_run_active"):
        return 0
    if status.startswith(STATUS_PREFIX + "ERROR") or status.startswith(
            STATUS_PREFIX + "STORAGE_ERROR"):
        return 1
    return 2
