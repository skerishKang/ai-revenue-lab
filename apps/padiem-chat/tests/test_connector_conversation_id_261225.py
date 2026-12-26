"""One rule names a connector's conversation, and it did not change when it moved."""
from __future__ import annotations

import asyncio
import hashlib
from datetime import date

import pytest

from app import connector_run_account, history_store_runs
from app.connector_conversation_id import connector_conversation_id


def _before_the_move(user_id: str, scope_key: str, day_ref: str) -> str:
    """The lines as they stood in history_store_runs before the move."""
    digest = hashlib.sha256(
        ("chat-pc-drive-conversation:" + user_id + ":" + scope_key + ":" + day_ref).encode("utf-8")
    ).hexdigest()
    return "chat_" + digest[:32]


CASES = [
    ("user_a", "token_a", "2026-12-25"),
    ("user_a", "token_a", "2026-12-26"),
    ("user_a", "token_b", "2026-12-25"),
    ("회원", "연결:1", "2026-12-25"),
    ("user_a", "token_a", ""),
]


@pytest.mark.parametrize("case", CASES)
def test_the_id_is_the_same_to_the_letter(case):
    assert connector_conversation_id(*case) == _before_the_move(*case)


def test_a_fixed_value_so_both_sides_cannot_drift_together():
    assert connector_conversation_id("user_a", "token_a", "2026-12-25") == "chat_d2fe6e6dcae85df5b84ee4c49ad246fe"


@pytest.mark.parametrize("case", CASES)
def test_the_history_store_files_work_under_that_id(case):
    class Store:
        async def conversation_exists(self, *_args, **_kwargs):
            return True

    user_id, scope_key, day = case
    filed = asyncio.run(history_store_runs._ensure_chat_pc_drive_conversation(
        Store(), user_id=user_id, scope_key=scope_key, day=day, title=""))
    assert filed == _before_the_move(*case)


def test_both_users_share_the_one_rule():
    assert history_store_runs.connector_conversation_id is connector_conversation_id
    assert connector_run_account.connector_conversation_id is connector_conversation_id


@pytest.mark.parametrize("stored, day", [
    ("2026-12-25T00:00:00.000Z", date(2026, 12, 25)),
    ("2026-12-25T23:59:59.999Z", date(2026, 12, 25)),
    ("2026-12-25T00:00:00.000+00:00", date(2026, 12, 25)),
    ("2026-12-25T23:59:59.999999+00:00", date(2026, 12, 25)),
    ("2026-12-25T08:59:59+09:00", date(2026, 12, 24)),
    ("2026-12-25 23:59:59", date(2026, 12, 25)),
])
def test_the_stored_time_gives_its_utc_day(stored, day):
    assert connector_run_account._utc_day(stored) == day


@pytest.mark.parametrize("stored", ["", None, "어제"])
def test_an_unreadable_time_is_an_error_not_a_guess(stored):
    with pytest.raises(ValueError):
        connector_run_account._utc_day(stored)
