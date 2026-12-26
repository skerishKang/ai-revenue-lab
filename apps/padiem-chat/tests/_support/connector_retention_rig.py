"""A host-shaped database for the connector retention tests.

Every committed migration on a real SQLite file opened the way the host opens
it (foreign keys on), the real history store over it, and a real on-disk object
store for the stored originals. Rows a test ages are stamped relative to one
fixed instant, so nothing here depends on the day the test runs.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from itertools import count
from types import SimpleNamespace

from app.d1_sqlite import SqliteD1, connect
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.history_constants import CONNECTOR_REQUEST_PREFIX, CONNECTOR_RUN_TITLE_PREFIX
from app.history_run_summary import RUN_TEXT_CLEARED
from app.local_cpython import apply_migrations
from app.local_r2 import LocalDiskR2

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
OWNER = "usr_" + "a" * 32
OTHER_OWNER = "usr_" + "b" * 32
WORKSPACE = "ws_" + "e" * 12
TOKEN = "mcp_token_one"
DEVICE = "dev_" + "d" * 24
ORIGINAL_PREFIX = "claw-model-context/v1/"

_serial = count(1)


def stamp(days_ago: float) -> str:
    moment = NOW - timedelta(days=days_ago)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def hex_id(prefix: str) -> str:
    return prefix + format(next(_serial), "032x")


def open_host(folder):
    connection = connect(str(folder / "chat.sqlite3"))
    apply_migrations(connection)
    for user_id in (OWNER, OTHER_OWNER):
        connection.execute(
            "INSERT INTO users (id, auth_provider, provider_subject, email, display_name, "
            "picture_url, created_at, updated_at) VALUES (?, 'google', ?, ?, '', '', ?, ?)",
            (user_id, "sub-" + user_id, user_id + "@example.test", stamp(400), stamp(400)),
        )
    bucket = LocalDiskR2(folder / "objects")
    binding = SqliteD1(connection)
    return SimpleNamespace(
        connection=connection, binding=binding, bucket=bucket, folder=folder,
        store=D1HistoryStore(binding, full_context_bucket=bucket),
    )


def age(host, conversation_id: str, days_ago: float) -> None:
    """Make every trace of activity in one conversation this old."""
    moment = stamp(days_ago)
    host.connection.execute(
        "UPDATE conversations SET created_at=?, updated_at=? WHERE id=?",
        (moment, moment, conversation_id))
    host.connection.execute(
        "UPDATE messages SET created_at=? WHERE conversation_id=?", (moment, conversation_id))
    host.connection.execute(
        "UPDATE claw_run_history SET created_at=?, updated_at=? WHERE conversation_id=?",
        (moment, moment, conversation_id))


def add_result(host, conversation_id: str, *, text: str = "PC 결과 " * 40) -> str:
    """One stored PC result: the message row and its full original beside it."""
    message_id = hex_id("msg_")
    host.connection.execute(
        "INSERT INTO messages (id, conversation_id, sequence_number, role, content, created_at) "
        "VALUES (?, ?, (SELECT COALESCE(MAX(sequence_number), 0) + 1 FROM messages "
        "WHERE conversation_id=?), 'assistant', ?, ?)",
        (message_id, conversation_id, conversation_id, text, stamp(0)))
    host.bucket.put(D1HistoryStore._context_key(conversation_id, message_id), text.encode("utf-8"))
    return message_id


async def connector_conversation(host, *, day: str = "2026-11-28", calls: int = 2,
                                 user_id: str = OWNER, token: str = TOKEN,
                                 idle_days: float = 3.0, status: str = "completed",
                                 tool: str = "pc_shell") -> tuple[str, list[str]]:
    """What the connector gateway leaves for some tool calls, staged by the real store."""
    conversation_id, run_ids = "", []
    for _ in range(calls):
        run_id = hex_id("chat_pcq_")
        conversation_id = await host.store.record_chat_pc_drive_run(
            user_id=user_id, run_id=run_id, workspace_id=WORKSPACE,
            user_text=CONNECTOR_REQUEST_PREFIX + tool, conversation_id=None,
            action="pc_files_query", title_prefix=CONNECTOR_RUN_TITLE_PREFIX,
            connector_scope_key=token, connector_day=day, connector_title="외부 AI PC 작업",
        )
        add_result(host, conversation_id)
        run_ids.append(run_id)
    host.connection.execute(
        "UPDATE claw_run_history SET status=? WHERE conversation_id=?", (status, conversation_id))
    age(host, conversation_id, idle_days)
    return conversation_id, run_ids


async def person_conversation(host, *, idle_days: float = 30.0, user_id: str = OWNER) -> str:
    conversation_id = await host.store.append_exchange(
        user_id, None, "오늘 일정 정리해줘", "정리했습니다.", None, product_scope=PRODUCT_SCOPE_CHAT)
    age(host, conversation_id, idle_days)
    return conversation_id


def call_record(host, *, days_ago: float, user_id: str = OWNER, job: str | None = None,
                created_at: str | None = None) -> str:
    """One connector call record; ``job`` is the dispatch it started, if it started one."""
    import hashlib

    record_id = hex_id("aud_")
    receipt = hashlib.sha256(job.encode("ascii")).hexdigest() if job else None
    host.connection.execute("PRAGMA foreign_keys = OFF")  # the token row is not what is tested
    try:
        host.connection.execute(
            "INSERT INTO padiem_mcp_audit (id, user_id, token_id, device_id, tool_name, "
            "request_digest, status, created_at, job_receipt_sha256) "
            "VALUES (?, ?, ?, ?, 'pc_shell', ?, 'ok', ?, ?)",
            (record_id, user_id, TOKEN, DEVICE, "d" * 64,
             created_at if created_at is not None else stamp(days_ago), receipt))
    finally:
        host.connection.execute("PRAGMA foreign_keys = ON")
    return record_id


def scalar(host, sql: str, *values):
    return host.connection.execute(sql, values).fetchone()[0]


def remains(host, conversation_id: str) -> tuple[int, int, int, int]:
    """(conversation rows, messages, runs, stored originals) still there for one conversation.

    A run whose text is gone does not count: its emptied row stays on purpose.
    """
    return (
        scalar(host, "SELECT COUNT(*) FROM conversations WHERE id=?", conversation_id),
        scalar(host, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", conversation_id),
        scalar(host, "SELECT COUNT(*) FROM claw_run_history WHERE conversation_id=? AND NOT "
               + RUN_TEXT_CLEARED, conversation_id),
        len(host.bucket.list({"prefix": ORIGINAL_PREFIX + conversation_id + "/"}).objects),
    )


def in_flight(*run_ids: str, complete: bool = True, fail: bool = False, jobs: tuple = ()):
    """A dispatch store's answer: these runs (and jobs) are unfinished, for whoever asks."""
    asked: list[str] = []

    async def read(user_id: str):
        asked.append(user_id)
        if fail:
            raise RuntimeError("the dispatch store did not answer")
        listed = [{"run_id": run_id, "dispatch_id": "dsp_" + format(index, "032x")}
                  for index, run_id in enumerate(run_ids, 1)]
        listed += [{"run_id": "run-of-" + job, "dispatch_id": job} for job in jobs]
        return {"complete": complete, "dispatches": listed}

    read.asked = asked
    return read
