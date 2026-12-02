"""A dry run counts the stored originals a real run deletes, every page of them (#9315).

The real run deletes everything under a conversation's original prefix, a page
at a time. The dry run printed before the first real run counted one page
(at most 1,000) per conversation, so it said fewer than the real run deleted.
Each test runs the dry run and then the real run on the same rows and compares.
"""
from __future__ import annotations

import pytest

import app.connector_retention as retention
from app.connector_retention import Periods, purge_connector_retention

from _support.connector_retention_rig import (
    NOW, ORIGINAL_PREFIX, add_result, age, connector_conversation, in_flight, open_host, scalar)

CONVERSATIONS = Periods(conversations=1)
ORIGINALS = Periods(originals=1)


@pytest.fixture
def host(tmp_path):
    opened = open_host(tmp_path)
    try:
        yield opened
    finally:
        opened.connection.close()


async def _run(host, *, periods, dry_run=False):
    return await purge_connector_retention(
        host.binding, periods=periods, in_flight=in_flight(), bucket=host.bucket, now=NOW,
        dry_run=dry_run)


async def _conversation_with_results(host, results: int) -> str:
    conversation, _ = await connector_conversation(host, calls=1, idle_days=5)
    for _ in range(results - 1):
        add_result(host, conversation)
    age(host, conversation, 5)
    return conversation


def _stored(host, conversation: str) -> int:
    """Every stored original of one conversation, read page by page to the end."""
    options = {"prefix": ORIGINAL_PREFIX + conversation + "/", "limit": 1000}
    total = 0
    while True:
        listing = host.bucket.list(options)
        total += len(listing.objects)
        if not listing.truncated:
            return total
        options = {**options, "cursor": listing.cursor}


@pytest.mark.parametrize("periods", [CONVERSATIONS, ORIGINALS], ids=["conversation", "originals"])
async def test_a_dry_run_counts_every_original_of_a_conversation_with_more_than_a_page_of_them(
        host, periods):
    conversation = await _conversation_with_results(host, results=1234)
    assert _stored(host, conversation) == 1234
    messages = scalar(host, "SELECT COUNT(*) FROM messages")

    preview = await _run(host, periods=periods, dry_run=True)

    assert preview["originals"] == 1234
    assert _stored(host, conversation) == 1234
    assert scalar(host, "SELECT COUNT(*) FROM messages") == messages

    deleted = await _run(host, periods=periods)

    assert deleted == preview
    assert _stored(host, conversation) == 0


@pytest.mark.parametrize("periods", [CONVERSATIONS, ORIGINALS], ids=["conversation", "originals"])
async def test_a_dry_run_stops_counting_where_the_delete_stops(host, monkeypatch, periods):
    monkeypatch.setattr(retention, "_LIST_PAGE_KEYS", 10)
    monkeypatch.setattr(retention, "_LIST_ROUNDS", 3)
    conversation = await _conversation_with_results(host, results=45)

    preview = await _run(host, periods=periods, dry_run=True)

    # Three pages of ten: what one real run deletes, and no more.
    assert preview["originals"] == 30
    assert _stored(host, conversation) == 45
    assert (await _run(host, periods=periods))["originals"] == 30
    assert _stored(host, conversation) == 15


async def test_a_dry_run_over_several_conversations_adds_up_what_the_real_run_deletes(host):
    sizes = (1001, 3)
    conversations = []
    for day, results in zip(("2026-11-25", "2026-11-26"), sizes):
        conversation, _ = await connector_conversation(host, day=day, calls=1, idle_days=5)
        for _ in range(results - 1):
            add_result(host, conversation)
        age(host, conversation, 5)
        conversations.append(conversation)

    preview = await _run(host, periods=Periods(conversations=1, originals=1), dry_run=True)

    assert preview["originals"] == sum(sizes)
    assert [_stored(host, c) for c in conversations] == list(sizes)
    assert await _run(host, periods=Periods(conversations=1, originals=1)) == preview
    assert [_stored(host, c) for c in conversations] == [0, 0]
