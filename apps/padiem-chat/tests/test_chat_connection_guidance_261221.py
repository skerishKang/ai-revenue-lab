"""Direct guidance for PC requests with no PC and for unconnected connectors."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.chat_connector_tools import (
    GMAIL_CONNECT_NOTE,
    GOOGLE_CALENDAR_CONNECT_NOTE,
    GOOGLE_DRIVE_CONNECT_NOTE,
    connector_connect_text,
    named_google_connector_services,
)
from app.chat_pc_note import (
    PC_NO_CONNECTION_TEXTS,
    pc_no_connection_text,
    pc_note_applies,
    pc_request_requires_pc,
)


@pytest.mark.parametrize("text", [
    "내 PC 파일 목록 보여줘",
    "내 컴퓨터 상태 알려줘",
    "PC 에 저장해 줘",
    "PC에서 파일 목록 보여줘",
    "Get-Date 실행해 줘",
    "`Get-Date`",
    "List files on my PC",
])
def test_pc_requests_are_recognized(text: str) -> None:
    assert pc_request_requires_pc(text) is True


@pytest.mark.parametrize("text", [
    "구글 드라이브에서 최근 파일 찾아줘",
    "지메일에서 중요 메일 검색해줘",
    "드라이브에서 견적서 찾아줘",
    "그 파일 열어줘",
    '문장 "이 파일을 삭제해"의 뜻을 설명해 줘',
    "PC 파일 목록",
    "PC가 뭐야",
    "오늘 날씨 어때?",
])
def test_connector_and_general_questions_are_not_pc_requests(text: str) -> None:
    assert pc_request_requires_pc(text) is False


@pytest.mark.asyncio
async def test_connected_connector_turn_stays_on_the_connector_path(monkeypatch) -> None:
    from app import chat_connection_guidance, chat_connector_tools

    async def no_connector_note(request, *, uid, user_text):
        return None

    async def connector_turn(request, *, uid, user_text):
        return True

    monkeypatch.setattr(
        chat_connector_tools, "connector_connect_guidance", no_connector_note,
    )
    monkeypatch.setattr(
        chat_connector_tools, "google_connector_turn_for_text", connector_turn,
    )
    result = await chat_connection_guidance.direct_connection_guidance(
        SimpleNamespace(), uid="owner", user_text="드라이브에서 견적서 찾아줘",
    )
    assert result is None


def test_no_pc_text_is_fixed_per_locale() -> None:
    assert pc_no_connection_text(None, language="ko") == PC_NO_CONNECTION_TEXTS["ko"]
    assert pc_no_connection_text(None, language="en") == PC_NO_CONNECTION_TEXTS["en"]
    english = SimpleNamespace(headers={"accept-language": "en-US,en;q=0.9"})
    assert pc_no_connection_text(english) == PC_NO_CONNECTION_TEXTS["en"]
    assert "PC" in PC_NO_CONNECTION_TEXTS["ko"]
    assert "My Computer" in PC_NO_CONNECTION_TEXTS["en"]


def test_connector_questions_never_carry_the_pc_sentence() -> None:
    assert pc_note_applies("구글 드라이브에서 최근 파일 찾아줘", ()) is False
    assert pc_note_applies("지메일에서 중요 메일 검색해줘", ()) is False
    assert pc_note_applies("내 PC 파일 목록 보여줘", ()) is True


def test_named_connector_services_and_notes() -> None:
    assert named_google_connector_services("구글 드라이브 파일") == ("drive",)
    assert named_google_connector_services("Gmail 확인") == ("gmail",)
    assert named_google_connector_services("Google Calendar 일정") == ("calendar",)
    assert connector_connect_text(("calendar",)) == GOOGLE_CALENDAR_CONNECT_NOTE
    assert connector_connect_text(("drive",)) == GOOGLE_DRIVE_CONNECT_NOTE
    assert connector_connect_text(("gmail",)) == GMAIL_CONNECT_NOTE
    english_drive = connector_connect_text(("drive",), language="en")
    assert "Google Drive needs to be connected" in english_drive
    assert "PC" not in english_drive
