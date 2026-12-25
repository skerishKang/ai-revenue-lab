"""구글이 필요 없는 PC 질문은 구글 연결 확인을 기다리지 않고, 확인의 답은 예전과 같다."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from _support.pc_tool_lanes import LISTED, PcLanes, RUN
from app import chat_connector_tools as connectors
from app import chat_pc_drive

DELAY = 0.5
PC_DRIVE = "내 PC의 D드라이브 목록 보여줘"


def ask(monkeypatch, text, *, granted=True, allowed=True, broken=False):
    """(상태 코드, 신호들, 길, 구글 확인을 부른 횟수, 걸린 시간). 구글 확인은 늘 DELAY만큼 걸린다."""
    lanes, asked = PcLanes(monkeypatch), []

    async def slow_google(_request, *, uid):
        asked.append(uid)
        await asyncio.sleep(DELAY)
        if broken:
            raise RuntimeError("google")
        reason = connectors.GRANT_REASON_GRANTED if granted else connectors.GRANT_REASON_NOT_CONNECTED
        return connectors.ConnectorToolGrant(reason=reason, drive=granted, calendar=granted, gmail=False)

    async def connection(*_args, **_asked):
        return chat_pc_drive.PC_CONNECTION_AVAILABLE

    async def authorize(**_who):
        return SimpleNamespace(
            allowed=allowed, code="usage_denied", user_message="한도", status_code=429, retry_after_seconds=None)

    connectors._GRANT_CACHE.clear()
    monkeypatch.setattr(connectors, "_grant_decision_for_uid", slow_google)
    monkeypatch.setattr(chat_pc_drive, "chat_pc_connection_state", connection)
    lanes.gate.authorize = authorize
    started = time.monotonic()
    status, frames = asyncio.run(lanes.frames("chat", text, pc_run_id=RUN))
    seconds = time.monotonic() - started
    connectors._GRANT_CACHE.clear()
    print("CHAT_TURN google=%d seconds=%.2f" % (len(asked), seconds))
    return SimpleNamespace(
        status=status, frames=frames, lanes=lanes, google=len(asked), seconds=seconds,
        answer="".join(value["delta"] for name, value in frames if name == "delta"))


@pytest.mark.parametrize("text", [PC_DRIVE, "C드라이브 폴더 보여줘", "내 컴퓨터에서 보고서 파일 찾아줘"])
def test_a_question_about_the_members_pc_does_not_wait_for_google(monkeypatch, text):
    found = ask(monkeypatch, text)
    assert (found.status, found.answer, found.google) == (200, LISTED, 0)
    assert found.lanes.sent_commands() == 1


@pytest.mark.parametrize("text", ["지난주에 올린 보고서 찾아줘", "내일 일정 뭐야"])
def test_a_question_google_may_answer_still_asks_first(monkeypatch, text):
    assert connectors.google_connector_broad_intent(text) in ("drive", "calendar")
    assert ask(monkeypatch, text).google >= 1


def test_naming_google_beside_the_pc_stays_with_google(monkeypatch):
    text = "내 PC에 있는 구글 드라이브 폴더 목록 보여줘"
    assert connectors.google_connector_intent(text)
    assert ask(monkeypatch, text).google >= 1


@pytest.mark.parametrize("state", [{"granted": False}, {"broken": True}], ids=["not-connected", "check-fails"])
def test_the_pc_answer_is_the_same_whatever_google_says(monkeypatch, state):
    found = ask(monkeypatch, PC_DRIVE, **state)
    assert (found.status, found.answer, found.frames[-1][1]["turn_status"]) == (200, LISTED, "complete")


def test_a_refused_usage_check_starts_neither_the_model_nor_the_pc(monkeypatch):
    found = ask(monkeypatch, PC_DRIVE, allowed=False)
    assert found.status == 429
    assert (found.lanes.model.calls, found.lanes.sent_commands()) == (0, 0)
