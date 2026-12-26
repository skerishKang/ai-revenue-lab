"""PC를 고르는 카드를 실제 화면에서 누른다. 화면, 채팅 길, 엔진, 저장소가 실제 것이고 모델과 PC만 대역이다."""
from __future__ import annotations

import pytest

from _support.pc_choice_rig import DESK, LAPTOP, THIRD, Member
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from _support.pc_screen import ASK, answered, ask, look, signed_in_everywhere  # noqa: F401

pytestmark = pytest.mark.no_model
NAMES = {DESK: "DESK-01 · 사무실 큰 책상", LAPTOP: "LAPTOP-02 · 집에서 쓰는 노트북", THIRD: "OLD-03"}
CARD = ".assistant-content .a2ui-surface"


@pytest.mark.parametrize("width, language, picked", [(1280, "ko-KR", "선택됨"), (390, "ko-KR", "선택됨"), (390, "en-US", "Selected")])
def test_a_press_continues_the_question_once_and_survives_a_reload(monkeypatch, tmp_path, width, language, picked):
    member = Member(monkeypatch, tmp_path, names=NAMES, on=[DESK, LAPTOP])

    async def scene(page):
        await ask(page)
        await page.wait_for_selector(CARD)
        card = page.locator(CARD)
        assert sorted(await card.locator("button").all_inner_texts()) == sorted([NAMES[DESK], NAMES[LAPTOP]])
        assert "작업을 완료했습니다" not in await page.inner_text("#messageList")
        assert "OLD-03" in await card.inner_text() and await page.locator("code[data-language=a2ui]").count() == 0
        wide = await page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert wide <= 0
        for button in await card.locator("button").all():
            box = await button.bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width
        await page.screenshot(path=tmp_path / "asked.png")
        await card.locator("button", has_text="LAPTOP-02").dblclick()
        await answered(page)
        assert picked in await page.locator("[data-a2ui-selected]").inner_text()
        await page.screenshot(path=tmp_path / "continued.png")
        assert member.commands == [("list", LAPTOP)]

        await page.reload()
        await page.wait_for_timeout(1500)
        if await page.locator(CARD).count() == 0:
            talk = member.db.execute("SELECT id FROM conversations").fetchone()["id"]
            await page.evaluate("id => window.PadiemChatConversationOpener.open(id)", talk)
        await page.wait_for_selector(CARD)
        await page.wait_for_function(
            "card => [...document.querySelectorAll(card + ' button')].every(button => button.disabled)", arg=CARD)
        assert member.commands == [("list", LAPTOP)]

    look(member, scene, width=width, language=language)
    assert member.members_words() == [ASK, NAMES[LAPTOP]]


def test_the_keyboard_can_choose(monkeypatch, tmp_path):
    member = Member(monkeypatch, tmp_path, names=NAMES, on=[DESK, LAPTOP])

    async def scene(page):
        await ask(page)
        await page.wait_for_selector(CARD)
        await page.focus("#messageInput")
        for _ in range(60):
            await page.keyboard.press("Shift+Tab")
            focused = await page.evaluate("() => document.activeElement.closest('.a2ui-surface') && document.activeElement.textContent")
            if focused:
                break
        assert focused in NAMES.values()
        await page.screenshot(path=tmp_path / "keyboard.png")
        await page.keyboard.press("Enter")
        await answered(page)
        assert [NAMES[device] for _kind, device in member.commands] == [focused]

    look(member, scene)


def test_a_screen_with_cards_off_is_asked_in_words(monkeypatch, tmp_path):
    member = Member(monkeypatch, tmp_path, names=NAMES, on=[DESK, LAPTOP])

    async def scene(page):
        await ask(page)
        await answered(page, "어느 PC에서 할까요?")
        assert await page.locator(".a2ui-surface, code[data-language=a2ui]").count() == 0
        await page.screenshot(path=tmp_path / "words.png")
        await ask(page, "사무실 큰 책상")
        await answered(page)

    look(member, scene, width=390, language="ko-KR", query="?a2ui=off")
    assert member.commands == [("list", DESK)]
