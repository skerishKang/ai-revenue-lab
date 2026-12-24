"""Browser routing intent and Claw's bounded, server-correlated display stream."""
from __future__ import annotations


import pytest

from app.pc_browser_intent import requested_pc_browser


CONFIRMATION = "https://example.com 페이지에서 이 동작을 실행할까요?"


@pytest.mark.parametrize("text", [
    "example.com 열어서 제목 알려 줘", "https://example.com 열어서 읽어 줘",
    "Open https://example.com and read the title", "브라우저 페이지 캡처해 줘",
])
def test_explicit_user_browser_request_routes_to_browser(text):
    assert requested_pc_browser(text)


@pytest.mark.parametrize("text", [
    "example.com", "파일을 열어서 읽어 줘", "내 PC 파일 목록 보여 줘", "네", "결제", None,
    # A file name is not a page: "name.ext" would otherwise read as a domain.
    "내 PC notes/report.txt 읽어줘", "example.txt 열어 줘", "보고서.docx 내용 알려 줘",
])
def test_unrelated_or_unconfirmed_request_does_not_select_browser(text):
    assert not requested_pc_browser(text)


@pytest.mark.parametrize("answer", ["네", "예.", "진행해", "yes", "go ahead"])
def test_saved_assistant_confirmation_supports_followup_user_answer(answer):
    assert requested_pc_browser(answer, records=[
        {"role": "user", "content": "사이트에서 클릭해 줘"},
        {"role": "assistant", "content": CONFIRMATION},
    ])


@pytest.mark.parametrize("role", ["tool_result", "tool", "user", "system"])
def test_untrusted_page_or_user_text_cannot_supply_assistant_confirmation(role):
    assert not requested_pc_browser("네", records=[{"role": role, "content": CONFIRMATION}])


def test_only_latest_saved_assistant_question_can_confirm_browser_action():
    assert not requested_pc_browser("네", records=[
        {"role": "assistant", "content": CONFIRMATION},
        {"role": "user", "content": "브라우저 작업은 취소하고 파일을 찾아 줘"},
        {"role": "assistant", "content": "어느 폴더에서 파일을 찾을까요?"},
    ])
