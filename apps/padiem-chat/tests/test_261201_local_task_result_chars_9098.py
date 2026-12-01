"""#9098: a verified admin's long local-task result is projected and stored in full.

The projection content bound is the verified grade's ``local_task_result_chars``
(member 1,000 / verified admin ``None``), resolved server-side through the
existing ``_history_tier_limits`` seam. Member behaviour is unchanged and a
failed determination falls back to the member row. Storage uses the same
verified bound, so an admin's original text is preserved and re-read exactly.
"""
from __future__ import annotations

import asyncio

import pytest

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS as PC_ADMIN_LIMITS
from padiem_ai_core.tier_limits import ADMIN_LIMITS as TIER_ADMIN, MEMBER_LIMITS, limits_for_admin
from app.history import D1HistoryStore
from app.history_text import HISTORY_PREVIEW_SUFFIX
from app.claw_local_task_result_projection import (
    LocalRunnerTerminalObservation, LocalTaskCommandCorrelation, LocalTaskOrigin,
    LocalTaskResultError, decide_local_task_result,
)
from _support.multi_tool_result_storage import OWNER, RUN, _database, _messages, _store, _stage_run

OBS = LocalRunnerTerminalObservation(
    command_id="cmd1", run_id="run1", tool_request_ref="tool1",
    request_id="req1", revision_ref="rev1", evidence_ref="ev1",
    request_fingerprint="a" * 64, sequence=1, state="acknowledged",
    termination="exited", exit_code=0,
)
ORIGIN = LocalTaskOrigin(
    user_id="user1", run_id="run1", conversation_id="chat_" + "c" * 32, workspace_id="ws1",
    correlation=LocalTaskCommandCorrelation(
        command_id="cmd1", tool_request_ref="tool1", request_id="req1",
        revision_ref="rev1", evidence_ref="ev1", request_fingerprint="a" * 64,
    ),
)


def _big(n: int) -> str:
    # Korean text without leading/trailing whitespace, so preserve_edges strip is a no-op.
    return "".join("가" if i % 2 else "나" for i in range(n))


def _admin_store_with_db():
    connection = _database()
    _stage_run(connection)
    store = _store(connection)

    async def admin(_user_id):
        return PC_ADMIN_LIMITS

    store._verified_pc_limits_for_owner = admin
    return connection, store


def test_admin_projection_preserves_text_over_member_bound():
    text = _big(50_000)
    decision = decide_local_task_result(
        origin=ORIGIN, observation=OBS, verified_text=text, content_char_limit=None,
    )
    assert decision.append is True and decision.status == "completed"
    assert decision.content == "PC 파일 읽기 결과:\n" + text
    assert len(decision.content) > 50_000


def test_member_projection_rejects_over_its_bound():
    with pytest.raises(LocalTaskResultError) as caught:
        decide_local_task_result(origin=ORIGIN, observation=OBS, verified_text=_big(1_500))
    assert caught.value.code == "local_task_result_not_bounded"


def test_member_bound_is_exactly_the_grade_value():
    # The member bound applies to the whole projected content, prefix included,
    # exactly as the previous fixed 1,000 did. Fill it to the edge, not by one.
    prefix = "PC 파일 읽기 결과:\n"
    keep = 1_000 - len(prefix)
    accepted = _big(keep)
    decision = decide_local_task_result(origin=ORIGIN, observation=OBS, verified_text=accepted)
    assert decision.content == prefix + accepted and len(decision.content) == 1_000
    with pytest.raises(LocalTaskResultError) as caught:
        decide_local_task_result(origin=ORIGIN, observation=OBS, verified_text=_big(keep + 1))
    assert caught.value.code == "local_task_result_not_bounded"


def test_grade_rows_carry_the_bound():
    assert MEMBER_LIMITS.local_task_result_chars == 1_000
    assert TIER_ADMIN.local_task_result_chars is None
    assert limits_for_admin(True).local_task_result_chars is None
    assert limits_for_admin(False).local_task_result_chars == 1_000


def test_store_limit_is_admin_none_member_1000_and_failsafe_member():
    admin_store = D1HistoryStore(object())  # grade seam only; no DB access

    async def admin(_user_id):
        return PC_ADMIN_LIMITS

    admin_store._verified_pc_limits_for_owner = admin
    assert asyncio.run(admin_store.local_task_result_char_limit("u")) is None

    failed_store = D1HistoryStore(object())

    async def failed(_user_id):
        raise RuntimeError("authority unavailable")

    failed_store._verified_pc_limits_for_owner = failed
    # A failed/unreadable determination is the member row, never admin.
    assert asyncio.run(failed_store.local_task_result_char_limit("u")) == 1_000


def test_admin_storage_preserves_full_text_and_member_truncates():
    body = "PC 파일 읽기 결과:\n" + _big(50_000)

    admin_connection, admin_store = _admin_store_with_db()
    assert asyncio.run(admin_store.append_local_task_result(
        user_id=OWNER, run_id=RUN, message_id="msg_ltr_" + "a" * 40,
        summary="exited/0", content=body, status="completed",
    )) is True
    admin_rows = _messages(admin_connection)
    assert len(admin_rows) == 1 and admin_rows[0]["content"] == body  # re-read exact

    member_connection = _database()
    _stage_run(member_connection)
    member_store = _store(member_connection)  # no grade resolver -> member row
    assert asyncio.run(member_store.append_local_task_result(
        user_id=OWNER, run_id=RUN, message_id="msg_ltr_" + "b" * 40,
        summary="exited/0", content=body, status="completed",
    )) is True
    stored = _messages(member_connection)[0]["content"]
    assert stored != body and stored.endswith(HISTORY_PREVIEW_SUFFIX)
    assert len(stored) <= 8_000
