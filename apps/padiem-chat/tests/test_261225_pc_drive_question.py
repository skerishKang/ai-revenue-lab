"""채팅 길에서 PC의 드라이브를 묻는 말은 구글 드라이브가 아니라 PC로 간다."""
from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from _support.lane_screen import google_calendar
from _support.pc_tool_lanes import LISTED, PcLanes, RUN
from _support.turn_save import OWNER
from app import chat_pc_drive, drive_general_grounding as drive
from app.drive_case_folder_engine import DriveCaseFolderEngineError

SCRIPTS = Path(__file__).resolve().parents[3] / ".github" / "scripts"


class Google:
    """구글 드라이브. 무엇을 찾아 달라고 했는지 기억한다."""

    def __init__(self, connected):
        self.connected, self.searched = connected, []

    async def general_search(self, *, workspace_ref, query):
        self.searched.append(query)
        if not self.connected:
            raise DriveCaseFolderEngineError("drive_not_connected", "not connected")
        return {"files": [], "more": False}


def ask(monkeypatch, text, *, pc=True, google=False):
    """(상태 코드, 마지막 신호, PC로 간 일의 수, 구글에서 찾은 말, 답)"""
    lanes, service = PcLanes(monkeypatch), Google(google)
    lanes.online = pc

    async def connection(*_args, **_asked):
        return chat_pc_drive.PC_CONNECTION_AVAILABLE if pc else chat_pc_drive.PC_CONNECTION_NONE

    async def projection(_uid):
        return SimpleNamespace(auth_session_id="session")

    async def workspace(*_args, **_asked):
        return "workspace"

    google_calendar(monkeypatch, connected=False)
    monkeypatch.setattr(chat_pc_drive, "chat_pc_connection_state", connection)
    monkeypatch.setattr(drive, "auth_ready", lambda _request: True)
    monkeypatch.setattr(drive, "current_user_id", lambda _request: OWNER)
    monkeypatch.setattr(drive, "mode_connector_read", workspace)
    make = lanes.chat_state

    def chat_state():
        app = make()
        app.state.identity_shadow_store = SimpleNamespace(load_projection=projection)
        app.state.control_plane_identity_authority = object()
        app.state.drive_case_folder_engine_client = service
        return app

    lanes.chat_state = chat_state
    status, frames = asyncio.run(lanes.frames("chat", text, pc_run_id=RUN))
    answer = "".join(value["delta"] for name, value in frames if name == "delta")
    return SimpleNamespace(
        status=status, last=frames[-1][1], pc_work=len(lanes.bridge.started) + len(lanes.commands),
        searched=service.searched, answer=answer)


PC_DRIVES = [
    "내 PC의 D드라이브 파일 목록을 봐줘", "내 컴퓨터 드라이브 보여줘", "C드라이브 목록 보여줘",
    "노트북 D: 드라이브에서 견적 파일 찾아줘", "USB 드라이브 내용 보여줘",
]


@pytest.mark.parametrize("google", [False, True], ids=["google-off", "google-on"])
@pytest.mark.parametrize("text", PC_DRIVES)
def test_a_question_about_a_pc_drive_runs_on_the_pc(monkeypatch, text, google):
    found = ask(monkeypatch, text, google=google)
    assert (found.status, found.last["done"], found.pc_work, found.searched) == (200, True, 1, [])


@pytest.mark.parametrize("text", ["드라이브 목록 보여줘", "드라이브에서 견적서 찾아줘"])
def test_a_bare_drive_goes_to_the_pc_when_google_cannot_answer(monkeypatch, text):
    found = ask(monkeypatch, text)
    assert (found.status, found.answer, found.pc_work) == (200, LISTED, 1)


@pytest.mark.parametrize(("text", "code"), [
    ("드라이브에서 견적서 찾아줘", "drive_not_connected"), ("드라이브 목록 보여줘", "drive_query_required")])
def test_without_a_pc_the_member_is_still_told_what_google_needs(monkeypatch, text, code):
    assert ask(monkeypatch, text, pc=False).last["error"]["code"] == code


def test_a_connected_google_drive_still_answers_a_bare_drive_question(monkeypatch):
    assert ask(monkeypatch, "드라이브에서 견적서 찾아줘", google=True).searched == ["견적서"]


@pytest.mark.parametrize("text", ["구글 드라이브에서 견적서 찾아줘", "내 PC에 있는 구글 드라이브 폴더 목록 보여줘"])
def test_naming_google_never_becomes_pc_work(monkeypatch, text):
    assert not drive.names_a_pc_drive(text)
    assert ask(monkeypatch, text).pc_work == 0


def test_the_hourly_pc_check_asks_the_pc(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    canary = importlib.import_module("pc_connector_canary")
    for prompt in (canary.PROMPT, canary.turn_prompt("사무실")):
        with pytest.MonkeyPatch.context() as patch:
            found = ask(patch, prompt)
            assert (found.status, found.pc_work, found.searched) == (200, 1, [])
