"""길이로 끊긴 답의 화면. "진행 중"이라고 적힌 답도 오류가 아니라 "이어서 받기"가 나온다."""
from __future__ import annotations

import pytest

pytest.importorskip("playwright.async_api")

from _support.answer_end_rig import MORE, STOP, Turn, WHOLE  # noqa: E402
from _support.pc_screen import answered, ask, look, signed_in_everywhere  # noqa: E402, F401

ENDS = {"cut": ([WHOLE, {"end": "length"}], True), "cut-more": ([WHOLE, MORE, {"end": "length"}], True),
        "more": ([WHOLE, MORE, STOP], False), "plain": ([WHOLE, STOP], False)}


@pytest.mark.parametrize("name", ENDS)
def test_end(monkeypatch, name):
    sent, go_on = ENDS[name]

    async def scene(page):
        await ask(page, "안녕하세요")
        await answered(page, WHOLE)
        await page.wait_for_function("() => !document.getElementById('messageInput').disabled")
        card = page.locator(".assistant-message").last
        assert await card.get_by_role("button", name="이어서 받기").count() == int(go_on)
        text = await card.inner_text()
        assert "불러오지 못했습니다" not in text and "턴상태" not in text and "이어가기" not in text

    look(Turn(monkeypatch, sent), scene)
