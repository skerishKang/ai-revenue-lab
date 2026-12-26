"""PC 질문 하나가 멀리 있는 서버를 기다리는 횟수와 순서. 명령은 사용량 확인이 허락한 뒤에만 나간다."""
from __future__ import annotations

import asyncio

import pytest

from _support.admission_wait_rig import Waiting
from _support.engine_over_loopback import CHOSEN
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app.identity_call_cache import CachedIdentityAuthority

pytestmark = pytest.mark.no_model
ASK = "내 PC의 D드라이브 목록 보여줘"
FOUND = "D드라이브에는 견적서.xlsx가 있습니다."
STEPS = [{"plan": "files_list", "action": "tool", "tool_id": "claw.pc.list_files", "arguments": {"path": "D:"}},
         {"action": "complete", "answer": FOUND}]


def run(turn, work):
    async def go():
        async with turn.running():
            return await work()

    try:
        return asyncio.run(asyncio.wait_for(go(), timeout=90))
    finally:
        print(getattr(turn, "engine_log", ""))


def test_the_member_is_looked_up_while_the_usage_is_checked_and_the_receipt_follows_the_answer(monkeypatch, tmp_path):
    turn = Waiting(monkeypatch, tmp_path, steps=STEPS)
    result, at = run(turn, lambda: turn.timed(text=ASK, first_choice="files_list"))
    assert result[0] == FOUND and turn.commands == [("list", CHOSEN)]
    assert [name for name, _at in turn.identity.asked] == ["member"]  # 한 번만 묻는다
    assert at["member"][0] < at["admit_usage"][1]
    assert at["record_usage"][1] > at["answer"][1]
    assert turn.authority.reservations() == 1 and turn.authority.events() == ["succeeded"]


def test_a_member_over_the_limit_is_refused_before_anything_is_sent_or_written(monkeypatch, tmp_path):
    turn = Waiting(monkeypatch, tmp_path, steps=STEPS, allowed=False)
    refused, _at = run(turn, lambda: turn.timed(text=ASK, first_choice="files_list"))
    assert isinstance(refused, Exception)
    assert turn.commands == [] and turn.scopes() == [] and turn.authority.events() == []
    assert turn.db.execute("SELECT count(*) FROM oracle_mesh_dispatch").fetchone()[0] == 0
    assert turn.db.execute("SELECT count(*) FROM messages WHERE content LIKE '%pc_scope:%'").fetchone()[0] == 0


def test_an_early_look_up_that_fails_decides_nothing(monkeypatch, tmp_path):
    """앞당겨 물은 것이 실패해도 차례는 그대로 가고, 서명된 호출이 스스로 다시 묻는다."""
    turn = Waiting(monkeypatch, tmp_path, steps=STEPS)
    real, seen = turn.identity.resolve_product_user_for_subject, []

    async def fails_once(**asked):
        seen.append(asked)
        if len(seen) == 1:
            raise RuntimeError("identity")
        return await real(**asked)

    turn.identity.resolve_product_user_for_subject = fails_once
    result, _at = run(turn, lambda: turn.timed(text=ASK, first_choice="files_list"))
    assert result[0] == FOUND and len(seen) == 2


def test_a_member_who_is_no_longer_linked_is_still_refused_by_the_signed_call(monkeypatch, tmp_path):
    turn = Waiting(monkeypatch, tmp_path, steps=STEPS)

    async def gone(**_asked):
        raise RuntimeError("not linked")

    turn.identity.resolve_product_user_for_subject = gone
    assert isinstance(turn.chat.state.control_plane_identity_authority, CachedIdentityAuthority)
    run(turn, lambda: turn.timed(text=ASK, first_choice="files_list"))
    assert turn.commands == []
