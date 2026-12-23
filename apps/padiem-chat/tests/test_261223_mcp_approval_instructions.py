"""#10306: approval guidance names the real menu and the exact retry rule."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import mcp_pc_attachment
from _support.claw_static import sheet
from _support.mcp_gateway_transport import gateway, post

MENU = "설정 → 고급 설정 → 연결된 AI"
RETRY = "같은 내용으로 다시 요청"


def test_pending_write_instruction_uses_real_menu_and_retry_phrase(gateway):
    result = post(gateway, "tools/call", params={
        "name": "pc_write", "arguments": {"path": "docs/a.txt", "content": "hello"},
    }).json()["result"]
    pending = result["structuredContent"]
    assert pending["status"] == "confirmation_required"
    text = pending["confirmation_instructions"]
    assert MENU in text
    assert "외부 AI에 같은 작업을 다시 요청해 주세요. 한 번 실행됩니다." in text
    assert "저장" not in text


@pytest.mark.asyncio
async def test_attachment_instruction_uses_real_menu_and_retry_phrase(monkeypatch):
    async def must_confirm(request, uid):
        return True

    monkeypatch.setattr(mcp_pc_attachment, "_write_confirmation_required", must_confirm)
    result = await mcp_pc_attachment.execute_pc_write_attachment(
        SimpleNamespace(), uid="usr_" + "a" * 32, device_id="dev_" + "b" * 32,
        token_id="mcp_" + "c" * 32, session=SimpleNamespace(), subject_id="sub",
        workspace_id="ws", arguments={"path": "docs/a.txt", "chat_attachment_id": "file_" + "d" * 32},
        approval_id=None, new_run_id=lambda: "run_fixture", append_notice=None,
    )
    assert result["status"] == "confirmation_required"
    assert MENU in result["answer"]
    assert RETRY in result["answer"]


def test_help_guides_point_to_the_real_menu_and_retry_rule():
    help_html = sheet("help.html")
    tutorial = sheet("help-tutorials/07-external-ai-connect.html")
    help_text = " ".join(help_html.split())
    tutorial_text = " ".join(tutorial.split())
    assert MENU in help_text and MENU in tutorial_text
    assert RETRY in help_text
    assert "같은 작업을 다시 요청" in tutorial_text
    assert "외부 AI 연결에서" not in help_text + tutorial_text
