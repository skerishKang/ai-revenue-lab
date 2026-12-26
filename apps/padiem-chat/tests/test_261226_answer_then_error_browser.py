"""온전한 답이 나온 뒤에는 오류도 다시 시도도 보이지 않는다. 서버 스트림에서 화면까지 한 번에 본다."""
from __future__ import annotations

import sys

import pytest

from _support.answer_end_rig import ASK, MORE, STOP, WHOLE, Turn
from _support.pc_screen import answered, ask, look
from _support.turn_save import OWNER

LAST = ".assistant-message .assistant-content"
FAILED = ("답변을 불러오지 못했습니다", "요청을 처리하지 못했습니다", "다시 시도", "Could not", "Retry")


@pytest.fixture(autouse=True)
def signed_in_everywhere(monkeypatch):
    for name, module in list(sys.modules.items()):
        if name.startswith("app.") and hasattr(module, "current_user_id"):
            monkeypatch.setattr(module, "current_user_id", lambda _request: OWNER)
            if hasattr(module, "auth_ready"):
                monkeypatch.setattr(module, "auth_ready", lambda _request: True)


async def reopened(page, turn):
    await page.reload()
    await page.wait_for_timeout(1500)
    if await page.locator(LAST).count() == 0:
        talk = turn.db.execute("SELECT id FROM conversations").fetchone()["id"]
        await page.evaluate("id => window.PadiemChatConversationOpener.open(id)", talk)
    await answered(page, "다음 답입니다.")


@pytest.mark.parametrize("width, language", [(1280, "ko-KR"), (390, "ko-KR"), (390, "en-US")])
def test_the_member_sees_only_the_answer(monkeypatch, tmp_path, width, language):
    turn = Turn(monkeypatch, [WHOLE, MORE, STOP], ["다음 답입니다.", STOP])

    async def seen(page, name):
        messages = await page.inner_text("#messageList")
        assert WHOLE in messages and "턴상태" not in messages
        assert not [words for words in FAILED if words in messages], messages
        assert await page.locator(".assistant-message .retry-button, .assistant-message [data-retry]").count() == 0
        await page.screenshot(path=tmp_path / (name + ".png"))

    async def scene(page):
        await ask(page, ASK)
        await answered(page, WHOLE)
        await page.wait_for_function("() => !document.querySelector('.assistant-message[aria-busy=true]')")
        await page.wait_for_timeout(700)
        await seen(page, "answer")
        await ask(page, "그럼 다음 질문")
        await answered(page, "다음 답입니다.")
        await reopened(page, turn)
        await page.wait_for_timeout(400)
        await seen(page, "reopened")

    look(turn, scene, width=width, language=language)
    assert [row[1:] for row in turn.saved()[0]] == [
        (ASK, "complete"), (WHOLE, "complete"), ("그럼 다음 질문", "complete"), ("다음 답입니다.", "complete")]
    assert turn.gate.calls == 2 and len(turn.server.asked) == 2


def test_an_answer_that_was_cut_is_still_told(monkeypatch, tmp_path):
    turn = Turn(monkeypatch, [WHOLE])

    async def scene(page):
        await ask(page, ASK)
        await answered(page, WHOLE)
        await page.wait_for_timeout(900)
        await page.screenshot(path=tmp_path / "cut.png")
        assert await page.locator(".assistant-message").last.get_by_role("button", name="이어서").count() >= 1

    look(turn, scene)
    assert turn.saved()[0][1][2] == "partial"
