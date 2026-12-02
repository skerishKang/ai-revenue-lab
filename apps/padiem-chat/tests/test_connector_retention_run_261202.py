"""How one connector retention pass runs: short writes, one at a time, an honest report (#9315).

The pass shares the host's database with two serving workers, so it must not
hold the writer lock for long, must not run twice at once, and must leave alone
anything that became active after it looked. It runs from the daily timer
command, which prints and does exactly what it did before when no period is set.
"""
from __future__ import annotations

import asyncio
import json

import pytest

import app.connector_retention as retention
import app.retention_purge as retention_purge
from app.connector_retention import (
    CALL_RECORD_DAYS_ENV, CONVERSATION_DAYS_ENV, ORIGINAL_DAYS_ENV, STATUS_PREFIX, Periods,
    exit_code, periods_from_env, purge_connector_retention, purge_under_lock, run_once)
from app.d1_sqlite import connect
from app.history import PRODUCT_SCOPE_CHAT
from app.history_mesh_in_flight import IN_FLIGHT_METHOD
from app.local_bootstrap import connector_retention_lock
from app.queue_store_proxy import QueueStoreClient

from _support.connector_retention_rig import (
    NOW, OWNER, add_result, age, call_record, connector_conversation, in_flight, open_host,
    person_conversation, remains, scalar, stamp)

ALL = Periods(conversations=1, originals=1, call_records=1)
GONE = (0, 0, 0, 0)
BOUND_SECONDS = 30


@pytest.fixture
def host(tmp_path):
    opened = open_host(tmp_path)
    try:
        yield opened
    finally:
        opened.connection.close()


@pytest.fixture
def timer_env(host, monkeypatch):
    """The daily timer's environment on a host that keeps its dispatch rows in this database."""
    monkeypatch.setenv("PADIEM_CHAT_CPYTHON_HOST", "1")
    monkeypatch.setenv("PADIEM_CHAT_LOCAL_DATA_DIR", str(host.folder))
    for name in ("PADIEM_LOCAL_DEV", "PC_QUEUE_BACKEND", "PC_QUEUE_ORIGIN",
                 "PC_QUEUE_SERVICE_SECRET", "PC_QUEUE_SERVICE_SECRET_FILE",
                 "PADIEM_CHAT_RETENTION_PURGE_DISABLED", CONVERSATION_DAYS_ENV,
                 ORIGINAL_DAYS_ENV, CALL_RECORD_DAYS_ENV):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


async def _run(host, *, periods=ALL, reader=None, **options):
    return await purge_connector_retention(
        host.binding, periods=periods, in_flight=in_flight() if reader is None else reader,
        bucket=host.bucket, now=NOW, **options)


def _watch_writes(host, monkeypatch, before=None):
    """Record how many rows each transaction deleted; ``before(n)`` runs ahead of the n-th."""
    sizes: list[int] = []
    original = host.binding.batch

    async def batch(statements):
        if before is not None:
            before(len(sizes) + 1)
        outcomes = await original(statements)
        sizes.append(sum(int((outcome.get("meta") or {}).get("changes") or 0)
                         for outcome in outcomes))
        return outcomes

    monkeypatch.setattr(host.binding, "batch", batch)
    return sizes


async def _long_conversation(host, results: int) -> str:
    conversation, _ = await connector_conversation(host, calls=1, idle_days=5)
    for _ in range(results - 1):
        add_result(host, conversation)
    age(host, conversation, 5)
    return conversation


# ---------------------------------------------------------------------------
# Short writes
# ---------------------------------------------------------------------------


async def test_a_long_conversation_is_deleted_in_short_transactions(host, monkeypatch):
    monkeypatch.setattr(retention, "_ROWS_PER_WRITE", 50)
    conversation = await _long_conversation(host, results=230)
    sizes = _watch_writes(host, monkeypatch)

    counts = await _run(host)

    assert remains(host, conversation) == GONE
    assert (counts["messages"], counts["runs"], counts["originals"]) == (231, 1, 230)
    # 231 messages in pieces of 50; the run row and the conversation row ride with the last piece.
    assert sizes == [50, 50, 50, 50, 33]


async def test_small_conversations_share_a_transaction_instead_of_one_commit_each(host, monkeypatch):
    conversations = [
        (await connector_conversation(host, day="2026-11-%02d" % day, idle_days=5))[0]
        for day in range(1, 13)]
    sizes = _watch_writes(host, monkeypatch)

    counts = await _run(host)

    assert all(remains(host, conversation) == GONE for conversation in conversations)
    assert counts["conversations"] == 12
    # 12 conversations x (4 messages + 2 runs + 1 row) = 84 rows: one commit, not 12.
    assert sizes == [84]


async def test_call_records_are_deleted_a_page_at_a_time(host, monkeypatch):
    monkeypatch.setattr(retention, "_ROWS_PER_WRITE", 20)
    for _ in range(65):
        call_record(host, days_ago=3)
    deletes: list[str] = []
    host.connection.set_trace_callback(
        lambda sql: deletes.append(sql) if sql.startswith("DELETE FROM padiem_mcp_audit") else None)

    counts = await _run(host)
    host.connection.set_trace_callback(None)

    assert counts["call_records"] == 65
    assert scalar(host, "SELECT COUNT(*) FROM padiem_mcp_audit") == 0
    assert len(deletes) == 4  # 20 + 20 + 20 + 5


# ---------------------------------------------------------------------------
# Activity that arrives after the pass looked
# ---------------------------------------------------------------------------


def _activity(host, conversation: str, kind: str, project: str = "") -> None:
    connection = host.connection
    if kind == "turn":
        connection.execute(
            "UPDATE conversations SET updated_at=? WHERE id=?", (stamp(0), conversation))
    elif kind == "message":
        add_result(host, conversation)
    elif kind == "run":
        connection.execute(
            "UPDATE claw_run_history SET updated_at=? WHERE conversation_id=?",
            (stamp(0), conversation))
    elif kind == "owner_delete":
        connection.execute(
            "UPDATE conversations SET deleted_at=? WHERE id=?", (stamp(0), conversation))
    elif kind == "pin":
        connection.execute("UPDATE conversations SET pinned=1 WHERE id=?", (conversation,))
    elif kind == "file":
        connection.execute(
            "UPDATE conversations SET project_id=? WHERE id=?", (project, conversation))
    else:
        connection.execute(
            "UPDATE conversations SET title='내 PC 정리 메모' WHERE id=?", (conversation,))


@pytest.mark.parametrize("kind", ["turn", "message", "run", "owner_delete", "pin", "file",
                                  "rename"])
async def test_activity_that_lands_before_the_first_write_leaves_everything(host, monkeypatch, kind):
    conversation, _ = await connector_conversation(host, idle_days=5)
    project = (await host.store.create_project(OWNER, "보관", "")).id
    sizes = _watch_writes(
        host, monkeypatch,
        before=lambda number: _activity(host, conversation, kind, project) if number == 1 else None)

    counts = await _run(host)

    expected = (1, 5, 2, 3) if kind == "message" else (1, 4, 2, 2)
    assert remains(host, conversation) == expected
    assert sizes == [0]
    assert (counts["conversations"], counts["messages"], counts["runs"],
            counts["originals"]) == (0, 0, 0, 0)


async def test_activity_that_lands_between_two_writes_stops_the_rest(host, monkeypatch):
    monkeypatch.setattr(retention, "_ROWS_PER_WRITE", 50)
    conversation = await _long_conversation(host, results=230)
    sizes = _watch_writes(
        host, monkeypatch,
        before=lambda number: _activity(host, conversation, "turn") if number == 2 else None)

    counts = await _run(host)

    # The oldest 50 messages were already gone; every later statement refused.
    assert sizes == [50, 0, 0, 0, 0]
    assert remains(host, conversation) == (1, 181, 1, 230)
    assert (counts["conversations"], counts["messages"], counts["originals"]) == (0, 50, 0)


# ---------------------------------------------------------------------------
# A bounded run, and the next one
# ---------------------------------------------------------------------------


async def test_a_run_that_is_out_of_time_stops_and_the_next_run_finishes(host, monkeypatch):
    monkeypatch.setattr(retention, "_ROWS_PER_WRITE", 4)
    conversations = [
        (await connector_conversation(host, day="2026-11-%02d" % day, idle_days=5))[0]
        for day in range(1, 11)]
    for _ in range(30):
        call_record(host, days_ago=5)
    ticks = iter(range(10_000))

    first = await _run(host, clock=lambda: next(ticks), budget_seconds=6)

    assert first["left"] == 1
    assert 0 < first["conversations"] < 10
    gone = [conversation for conversation in conversations if remains(host, conversation) == GONE]
    assert len(gone) == first["conversations"]

    second = await _run(host)

    assert second["left"] == 0
    assert first["conversations"] + second["conversations"] == 10
    assert all(remains(host, conversation) == GONE for conversation in conversations)
    assert first["call_records"] + second["call_records"] == 30


async def test_two_runs_at_once_do_the_work_once(host):
    conversation, _ = await connector_conversation(host, idle_days=5)
    call_record(host, days_ago=5)
    other_process = connect(str(host.folder / "chat.sqlite3"))
    looking, go_on = asyncio.Event(), asyncio.Event()

    async def held_up(user_id):
        looking.set()
        await go_on.wait()
        return {"complete": True, "dispatches": []}

    try:
        first = asyncio.create_task(purge_under_lock(
            host.connection, periods=ALL, in_flight=held_up, bucket=host.bucket, now=NOW))
        await asyncio.wait_for(looking.wait(), BOUND_SECONDS)

        second = await purge_under_lock(
            other_process, periods=ALL, in_flight=in_flight(), bucket=host.bucket, now=NOW)
        assert second is None
        assert remains(host, conversation) == (1, 4, 2, 2)
        # A dry run only reads: it neither waits for the lock nor is turned away.
        preview = await purge_under_lock(
            other_process, periods=ALL, in_flight=in_flight(), bucket=host.bucket, now=NOW,
            dry_run=True)
        assert preview["conversations"] == 1

        go_on.set()
        counts = await asyncio.wait_for(first, BOUND_SECONDS)
        assert (counts["conversations"], counts["call_records"]) == (1, 1)
        assert remains(host, conversation) == GONE

        # The lock is let go: the next run is not turned away, and finds nothing left.
        after = await purge_under_lock(
            other_process, periods=ALL, in_flight=in_flight(), bucket=host.bucket, now=NOW)
        assert after is not None and not any(after.values())
    finally:
        go_on.set()
        other_process.close()


async def test_a_dry_run_reports_what_a_real_run_deletes_and_deletes_nothing(host):
    gone, _ = await connector_conversation(host, day="2026-11-26", calls=3, idle_days=5)
    held, held_runs = await connector_conversation(host, day="2026-11-27", idle_days=5,
                                                   status="running")
    person = await person_conversation(host)
    renamed = await person_conversation(host)
    host.connection.execute(
        "UPDATE conversations SET title='외부 AI 도구 요청: 메모' WHERE id=?", (renamed,))
    job = "dsp_" + "5" * 32
    for _ in range(4):
        call_record(host, days_ago=5)
    call_record(host, days_ago=5, job=job)
    call_record(host, days_ago=0.2)
    reader = in_flight(held_runs[0], jobs=(job,))
    before = [remains(host, conversation) for conversation in (gone, held, person, renamed)]

    preview = await _run(host, reader=reader, dry_run=True)

    assert [remains(host, c) for c in (gone, held, person, renamed)] == before
    assert scalar(host, "SELECT COUNT(*) FROM padiem_mcp_audit") == 6
    assert (preview["conversations"], preview["messages"], preview["runs"], preview["originals"],
            preview["call_records"]) == (1, 6, 3, 3, 4)
    assert (preview["kept_unfinished"], preview["kept_not_connector"],
            preview["kept_receipts"]) == (1, 1, 1)

    assert await _run(host, reader=reader) == preview


async def test_a_dry_run_for_originals_alone_counts_them_and_deletes_none(host):
    conversation, _ = await connector_conversation(host, calls=3, idle_days=5)

    preview = await _run(host, periods=Periods(originals=1), dry_run=True)

    assert remains(host, conversation) == (1, 6, 3, 3)
    assert (preview["originals"], preview["conversations"]) == (3, 0)
    assert (await _run(host, periods=Periods(originals=1)))["originals"] == 3
    assert remains(host, conversation) == (1, 6, 3, 0)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [None, "", "  ", "0", "-1", "1.5", "abc", "1d", "+1"])
def test_a_value_that_is_not_a_positive_whole_number_of_days_sets_no_period(raw):
    env = {} if raw is None else {CONVERSATION_DAYS_ENV: raw, ORIGINAL_DAYS_ENV: raw,
                                  CALL_RECORD_DAYS_ENV: raw}
    assert periods_from_env(env) == Periods() and not periods_from_env(env).any
    assert run_once(env) is None


def test_each_kind_has_its_own_period():
    env = {CONVERSATION_DAYS_ENV: "1", ORIGINAL_DAYS_ENV: " 7 ", CALL_RECORD_DAYS_ENV: "30"}
    assert periods_from_env(env) == Periods(conversations=1, originals=7, call_records=30)
    assert periods_from_env({CALL_RECORD_DAYS_ENV: "1"}) == Periods(call_records=1)


# ---------------------------------------------------------------------------
# The daily timer command
# ---------------------------------------------------------------------------


async def _stage_for_the_timer(host):
    conversation, runs = await connector_conversation(host, idle_days=30)
    person = await person_conversation(host, idle_days=30)
    record = call_record(host, days_ago=30)
    return conversation, runs, person, record


def test_with_no_period_the_daily_command_prints_and_does_what_it_did_before(
        host, timer_env, capsys):
    conversation, _, person, _ = asyncio.run(_stage_for_the_timer(host))

    assert retention_purge.main(["--once"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and lines[0].startswith(retention_purge.STATUS_PREFIX + "ok ")
    assert remains(host, conversation) == (1, 4, 2, 2)
    assert remains(host, person) == (1, 2, 0, 0)
    assert scalar(host, "SELECT COUNT(*) FROM padiem_mcp_audit") == 1


def test_with_periods_the_daily_command_deletes_and_reports_counts_only(host, timer_env, capsys):
    conversation, runs, person, record = asyncio.run(_stage_for_the_timer(host))
    for name in (CONVERSATION_DAYS_ENV, ORIGINAL_DAYS_ENV, CALL_RECORD_DAYS_ENV):
        timer_env.setenv(name, "1")

    assert retention_purge.main(["--once"]) == 0

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert len(lines) == 2 and lines[0].startswith(retention_purge.STATUS_PREFIX + "ok ")
    assert lines[1].startswith(STATUS_PREFIX + "ok detail=")
    detail = json.loads(lines[1].split("detail=", 1)[1])
    assert all(type(value) is int for value in detail.values())
    assert (detail["conversations"], detail["messages"], detail["runs"], detail["originals"],
            detail["call_records"], detail["left"]) == (1, 4, 2, 2, 1, 0)
    assert (detail["conversation_days"], detail["original_days"],
            detail["call_record_days"]) == (1, 1, 1)
    for private in (conversation, person, record, OWNER, *runs):
        assert private not in out
    assert remains(host, conversation) == GONE
    assert remains(host, person) == (1, 2, 0, 0)


def test_the_dry_run_flag_reaches_this_pass(host, timer_env, capsys):
    conversation, _, _, _ = asyncio.run(_stage_for_the_timer(host))
    timer_env.setenv(CONVERSATION_DAYS_ENV, "1")

    assert retention_purge.main(["--once", "--dry-run"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[1].startswith(STATUS_PREFIX + "dry_run detail=")
    assert json.loads(lines[1].split("detail=", 1)[1])["conversations"] == 1
    assert remains(host, conversation) == (1, 4, 2, 2)


def test_the_switch_that_stops_the_retention_timer_stops_this_pass_too(host, timer_env, capsys):
    conversation, _, _, _ = asyncio.run(_stage_for_the_timer(host))
    timer_env.setenv(CONVERSATION_DAYS_ENV, "1")
    timer_env.setenv("PADIEM_CHAT_RETENTION_PURGE_DISABLED", "1")

    assert retention_purge.main(["--once"]) == 2
    assert len(capsys.readouterr().out.splitlines()) == 1
    assert run_once() == STATUS_PREFIX + "SKIPPED reason=disabled_by_env"
    assert remains(host, conversation) == (1, 4, 2, 2)


def test_without_the_host_flag_no_run_is_claimed():
    status = run_once({CONVERSATION_DAYS_ENV: "1"})
    assert status == STATUS_PREFIX + "SKIPPED reason=cpython_host_entry_required"
    assert exit_code(status) == 2


def test_a_run_already_under_way_is_said_and_is_not_a_failure(host, timer_env):
    conversation, _, _, _ = asyncio.run(_stage_for_the_timer(host))
    timer_env.setenv(CONVERSATION_DAYS_ENV, "1")
    other_process = connect(str(host.folder / "chat.sqlite3"))
    lock = connector_retention_lock(other_process)
    assert lock.acquire(wait=False) is True
    try:
        status = run_once()
    finally:
        lock.release()
        other_process.close()

    assert status == STATUS_PREFIX + "SKIPPED reason=another_run_active"
    assert exit_code(status) == 0
    assert remains(host, conversation) == (1, 4, 2, 2)


@pytest.mark.parametrize("line, code", [
    (None, 0),
    (STATUS_PREFIX + "ok detail={}", 0),
    (STATUS_PREFIX + "dry_run detail={}", 0),
    (STATUS_PREFIX + "ERROR reason=connector_retention_failed", 1),
    (STATUS_PREFIX + "STORAGE_ERROR reason=database_unavailable", 1),
    (STATUS_PREFIX + "SKIPPED reason=disabled_by_env", 2),
])
def test_a_failed_pass_fails_the_daily_command(monkeypatch, capsys, line, code):
    monkeypatch.setattr(retention_purge, "run_once",
                        lambda **_kw: retention_purge.STATUS_PREFIX + "ok detail={}")
    monkeypatch.setattr(retention, "run_once", lambda **_kw: line)

    assert retention_purge.main(["--once"]) == code
    assert len(capsys.readouterr().out.splitlines()) == (1 if line is None else 2)


def test_a_storage_fault_is_reported_and_not_raised(host, timer_env, monkeypatch):
    timer_env.setenv(CALL_RECORD_DAYS_ENV, "1")
    call_record(host, days_ago=30)

    async def broken(*_args, **_kw):
        raise RuntimeError("row content must never reach the status line")

    monkeypatch.setattr(retention, "purge_under_lock", broken)

    status = run_once()

    assert status == STATUS_PREFIX + "ERROR reason=connector_retention_failed"
    assert "row content" not in status


# ---------------------------------------------------------------------------
# Who is asked about unfinished work
# ---------------------------------------------------------------------------


def test_on_a_host_switched_to_the_queue_the_queue_is_asked(host, timer_env):
    timer_env.setenv("PC_QUEUE_BACKEND", "com2")
    timer_env.setenv("PC_QUEUE_ORIGIN", "https://queue.example.test")
    timer_env.setenv("PC_QUEUE_SERVICE_SECRET", "s" * 32)
    asked = []

    reader, client = retention._host_in_flight_reader(host.binding)
    assert isinstance(client, QueueStoreClient)

    async def call(method, **arguments):
        asked.append((method, arguments))
        return {"complete": True, "dispatches": []}

    client.call = call
    assert asyncio.run(reader(OWNER)) == {"complete": True, "dispatches": []}
    assert asked == [(IN_FLIGHT_METHOD, {"user_id": OWNER})]
    assert IN_FLIGHT_METHOD == "oracle_mesh_owner_in_flight"


def test_a_queue_this_run_cannot_reach_is_not_known_and_keeps_unfinished_work(host, timer_env):
    """Switched to the queue but its secret cannot be read: never fall back to this database."""
    unfinished, _ = asyncio.run(connector_conversation(
        host, day="2026-11-27", idle_days=30, status="running"))
    finished, _ = asyncio.run(connector_conversation(host, day="2026-11-28", idle_days=30))
    receipt = call_record(host, days_ago=30, job="dsp_" + "7" * 32)
    timer_env.setenv("PC_QUEUE_BACKEND", "com2")
    timer_env.setenv("PC_QUEUE_ORIGIN", "https://queue.example.test")
    timer_env.setenv("PC_QUEUE_SERVICE_SECRET_FILE", str(host.folder / "no-such-secret"))
    for name in (CONVERSATION_DAYS_ENV, CALL_RECORD_DAYS_ENV):
        timer_env.setenv(name, "1")

    assert retention._host_in_flight_reader(host.binding) == (None, None)
    status = run_once()

    detail = json.loads(status.split("detail=", 1)[1])
    assert (detail["conversations"], detail["kept_unfinished"], detail["kept_receipts"],
            detail["owners_unknown"]) == (1, 1, 1, 1)
    assert remains(host, unfinished) == (1, 4, 2, 2)
    assert remains(host, finished) == GONE
    assert [row[0] for row in host.connection.execute("SELECT id FROM padiem_mcp_audit")] == [receipt]


async def test_a_person_can_still_read_a_connector_conversation_that_is_inside_the_period(host):
    conversation, _ = await connector_conversation(host, idle_days=0.5)

    await _run(host)

    shown = await host.store.get_conversation(OWNER, conversation, product_scope=PRODUCT_SCOPE_CHAT)
    assert shown is not None and len(shown["messages"]) == 4
