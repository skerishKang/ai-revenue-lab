"""A caller that only asks whether a conversation is there does not read its messages (#9315).

Every connector tool call first finds the day's connector conversation. It used
to do that by reading the whole conversation, so the cost of one tool call grew
with every PC result the day had already stored: the read measured slowest on
the connector route. These tests stage rows through the real store over every
committed migration and count the work SQLite does, so the bound does not
depend on how fast the machine is.
"""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from app import mcp_browser_context
from app.d1_sqlite import SqliteD1, connect
from app.history import D1HistoryStore, HistoryForbidden, PRODUCT_SCOPE_CHAT
from app.history_constants import CONNECTOR_RUN_TITLE_PREFIX, KNOWN_PRODUCT_SCOPES
from app.local_cpython import apply_migrations
from app.local_r2 import LocalDiskR2

OWNER = "usr_" + "a" * 32
OTHER_OWNER = "usr_" + "b" * 32
WORKSPACE = "ws_" + "e" * 12
TOKEN = "mcp_token_one"
DAY = "2026-12-01"
LABEL = "외부 AI 도구 요청: pc_shell"


@pytest.fixture
def host(tmp_path):
    connection = connect(str(tmp_path / "chat.sqlite3"))
    apply_migrations(connection)
    for user_id in (OWNER, OTHER_OWNER):
        connection.execute(
            "INSERT INTO users (id, auth_provider, provider_subject, email, display_name, "
            "picture_url, created_at, updated_at) VALUES (?, 'google', ?, ?, '', '', ?, ?)",
            (user_id, "sub-" + user_id, user_id + "@example.test",
             "2026-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z"))
    bucket = LocalDiskR2(tmp_path / "objects")
    store = D1HistoryStore(SqliteD1(connection), full_context_bucket=bucket)
    try:
        yield SimpleNamespace(connection=connection, store=store, bucket=bucket)
    finally:
        connection.close()


_run_serial = iter(range(1, 1_000_000))


async def _call(host, *, user_id=OWNER, token=TOKEN, day=DAY, receipt=False) -> str:
    """One connector tool call, staged the way the gateway stages it."""
    run_id = "chat_pcq_" + format(next(_run_serial), "032x")
    return await host.store.record_chat_pc_drive_run(
        user_id=user_id, run_id=run_id, workspace_id=WORKSPACE, user_text=LABEL,
        conversation_id=None, action="pc_files_query", title_prefix=CONNECTOR_RUN_TITLE_PREFIX,
        connector_scope_key=token, connector_day=day, connector_title="외부 AI PC 작업",
        **({"retain_shell_receipt": True} if receipt else {}))


def _fill(host, conversation_id: str, results: int) -> None:
    """Stored PC results: a few kilobytes each, like the ones the connector leaves."""
    start = host.connection.execute(
        "SELECT COALESCE(MAX(sequence_number), 0) FROM messages WHERE conversation_id=?",
        (conversation_id,)).fetchone()[0]
    host.connection.executemany(
        "INSERT INTO messages (id, conversation_id, sequence_number, role, content, created_at) "
        "VALUES (?, ?, ?, 'assistant', ?, '2026-12-01T00:00:00.000Z')",
        [("msg_" + format(next(_run_serial), "032x"), conversation_id, start + index,
          "PC 결과 " * 600) for index in range(1, results + 1)])


class _Work:
    """What SQLite did between enter and exit: statements run, and virtual-machine steps."""

    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection
        self.statements: list[str] = []
        self.steps = 0

    def __enter__(self):
        def tick():
            self.steps += 1
            return 0

        self._connection.set_trace_callback(self.statements.append)
        self._connection.set_progress_handler(tick, 1)
        return self

    def __exit__(self, *_exc):
        self._connection.set_trace_callback(None)
        self._connection.set_progress_handler(None, 1)

    @property
    def read_message_content(self) -> bool:
        return any("content" in sql and "FROM messages" in sql and sql.lstrip().startswith("SELECT")
                   for sql in self.statements)


# ---------------------------------------------------------------------------
# The connector's own conversation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("receipt", [False, True])
async def test_a_connector_call_does_not_read_the_messages_of_the_day_s_conversation(host, receipt):
    conversation = await _call(host, receipt=receipt)
    _fill(host, conversation, results=300)

    with _Work(host.connection) as work:
        assert await _call(host, receipt=receipt) == conversation

    assert not work.read_message_content


@pytest.mark.parametrize("receipt", [False, True])
async def test_a_connector_call_costs_the_same_however_much_the_day_has_stored(host, receipt):
    conversation = await _call(host, receipt=receipt)
    _fill(host, conversation, results=20)
    with _Work(host.connection) as small:
        await _call(host, receipt=receipt)

    _fill(host, conversation, results=3000)
    with _Work(host.connection) as large:
        await _call(host, receipt=receipt)

    # 150 times the stored results; reading them took tens of thousands of steps more.
    assert large.steps <= small.steps + 200, (small.steps, large.steps)


async def test_the_day_s_conversation_is_still_found_and_reused(host):
    first = await _call(host)
    again = await _call(host)
    next_day = await _call(host, day="2026-12-02")
    other_token = await _call(host, token="mcp_token_two")
    other_owner = await _call(host, user_id=OTHER_OWNER)

    assert again == first
    assert len({first, next_day, other_token, other_owner}) == 4
    assert host.connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 4
    assert host.connection.execute(
        "SELECT COUNT(*) FROM messages WHERE conversation_id=?", (first,)).fetchone()[0] == 2


@pytest.mark.parametrize("receipt", [False, True])
async def test_a_day_s_conversation_the_owner_deleted_is_not_brought_back(host, receipt):
    conversation = await _call(host, receipt=receipt)
    assert await host.store.delete_conversation(
        OWNER, conversation, product_scope=PRODUCT_SCOPE_CHAT) is True

    with pytest.raises(HistoryForbidden):
        await _call(host, receipt=receipt)

    assert host.connection.execute(
        "SELECT deleted_at IS NOT NULL FROM conversations WHERE id=?",
        (conversation,)).fetchone()[0] == 1
    assert host.connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1


# ---------------------------------------------------------------------------
# The read itself
# ---------------------------------------------------------------------------


async def test_it_answers_exactly_when_the_full_read_would_have_found_the_conversation(host):
    mine = await _call(host)
    theirs = await _call(host, user_id=OTHER_OWNER)
    deleted = await _call(host, day="2026-11-30")
    await host.store.delete_conversation(OWNER, deleted, product_scope=PRODUCT_SCOPE_CHAT)
    unknown = "chat_" + "9" * 32

    assert len(KNOWN_PRODUCT_SCOPES) > 1
    for scope in sorted(KNOWN_PRODUCT_SCOPES):
        for owner in (OWNER, OTHER_OWNER):
            for conversation in (mine, theirs, deleted, unknown):
                found = await host.store.get_conversation(owner, conversation, product_scope=scope)
                assert await host.store.conversation_exists(
                    owner, conversation, product_scope=scope) is (found is not None)
    assert await host.store.conversation_exists(
        OWNER, mine, product_scope=PRODUCT_SCOPE_CHAT) is True
    for owner, conversation, scope in (
            (OTHER_OWNER, mine, PRODUCT_SCOPE_CHAT), (OWNER, deleted, PRODUCT_SCOPE_CHAT),
            (OWNER, unknown, PRODUCT_SCOPE_CHAT),
            *((OWNER, mine, other) for other in KNOWN_PRODUCT_SCOPES - {PRODUCT_SCOPE_CHAT})):
        assert await host.store.conversation_exists(
            owner, conversation, product_scope=scope) is False


async def test_it_refuses_a_product_it_does_not_know_like_the_full_read(host):
    conversation = await _call(host)
    for read in (host.store.get_conversation, host.store.conversation_exists):
        with pytest.raises(Exception):
            await read(OWNER, conversation, product_scope="not-a-product")


async def test_it_reads_one_row_and_no_message(host):
    conversation = await _call(host)
    _fill(host, conversation, results=500)

    with _Work(host.connection) as work:
        assert await host.store.conversation_exists(
            OWNER, conversation, product_scope=PRODUCT_SCOPE_CHAT) is True

    assert len(work.statements) == 1 and "FROM messages" not in work.statements[0]
    assert work.steps < 100


# ---------------------------------------------------------------------------
# The other callers that only ask whether it is there
# ---------------------------------------------------------------------------


async def test_a_scheduled_rule_finds_its_conversation_without_reading_it(host):
    conversation = await host.store.ensure_claw_automation_conversation(
        user_id=OWNER, rule_id="rule_daily_1", rule_name="매일 정리")
    _fill(host, conversation, results=300)

    with _Work(host.connection) as work:
        assert await host.store.ensure_claw_automation_conversation(
            user_id=OWNER, rule_id="rule_daily_1", rule_name="매일 정리") == conversation

    assert not work.read_message_content
    assert host.connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1


PRINCIPAL = {"owner_id": OWNER, "token_id": TOKEN, "device_id": "dev_" + "d" * 24}


async def test_the_connector_s_browser_page_is_found_without_reading_its_conversation(host):
    conversation = await _call(host)
    _fill(host, conversation, results=300)
    assert await mcp_browser_context.save_browser_context(
        host.store, PRINCIPAL, url="https://example.test/page", conversation_id=conversation)

    with _Work(host.connection) as work:
        context = await mcp_browser_context.load_browser_context(host.store, PRINCIPAL)

    assert context is not None and context["conversation_id"] == conversation
    assert not work.read_message_content


async def test_the_connector_s_browser_page_is_still_abandoned_with_its_conversation(host):
    conversation = await _call(host)
    assert await mcp_browser_context.save_browser_context(
        host.store, PRINCIPAL, url="https://example.test/page", conversation_id=conversation)
    await host.store.delete_conversation(OWNER, conversation, product_scope=PRODUCT_SCOPE_CHAT)

    assert await mcp_browser_context.load_browser_context(host.store, PRINCIPAL) is None


async def test_a_store_that_only_has_the_full_read_is_still_asked(host):
    """An older store double answers through the read it has; the answer is the same."""
    conversation = await _call(host)
    assert await mcp_browser_context.save_browser_context(
        host.store, PRINCIPAL, url="https://example.test/page", conversation_id=conversation)
    asked = []

    class _FullReadOnly:
        full_context_bucket = host.bucket

        async def get_conversation(self, owner, conversation_id, *, product_scope):
            asked.append((owner, conversation_id, product_scope))
            return {"id": conversation_id} if conversation_id == conversation else None

    context = await mcp_browser_context.load_browser_context(_FullReadOnly(), PRINCIPAL)

    assert context is not None and asked == [(OWNER, conversation, PRODUCT_SCOPE_CHAT)]
