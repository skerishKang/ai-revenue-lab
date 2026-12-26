"""PC를 고르는 카드를 실제 화면에서 누른다. 화면, 채팅 길, 엔진, 저장소가 실제 것이고 모델과 PC만 대역이다."""
from __future__ import annotations

import asyncio
import json
import sys

import pytest

pytest.importorskip("playwright.async_api")
from playwright.async_api import async_playwright  # noqa: E402
import uvicorn  # noqa: E402

from _support.pc_choice_rig import DESK, FOUND, LAPTOP, THIRD, Member  # noqa: E402
from _support.engine_over_loopback import OWNER  # noqa: E402
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: E402,F401

pytestmark = pytest.mark.no_model
ASK = "내 PC의 D드라이브 목록 보여줘"
NAMES = {DESK: "DESK-01 · 사무실 큰 책상", LAPTOP: "LAPTOP-02 · 집에서 쓰는 노트북", THIRD: "OLD-03"}
SIGNED_IN = {"ok": True, "ready": True, "authenticated": True, "history_ready": True, "project_files_ready": True,
             "user": {"name": "시험 사용자", "email": "tester@example.com"},
             "shared_login_enabled": True, "shared_session_present": True}
CARD = ".assistant-content .a2ui-surface"


@pytest.fixture(autouse=True)
def signed_in_everywhere(monkeypatch):
    for name, module in list(sys.modules.items()):
        if name.startswith("app.") and hasattr(module, "current_user_id"):
            monkeypatch.setattr(module, "current_user_id", lambda _request: OWNER)
            if hasattr(module, "auth_ready"):
                monkeypatch.setattr(module, "auth_ready", lambda _request: True)


def look(member, scene, *, width=1280, language="ko", query=""):
    async def go():
        async with member.running(), async_playwright() as pw:
            member.app.state.orchestration_bridge = member.chat.state.orchestration_bridge
            server = uvicorn.Server(uvicorn.Config(member.app, host="127.0.0.1", port=0, log_level="error", lifespan="off"))
            serving = asyncio.ensure_future(server.serve())
            while not server.started:
                await asyncio.sleep(0.01)
            origin = "http://127.0.0.1:%d" % server.servers[0].sockets[0].getsockname()[1]
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context(viewport={"width": width, "height": 860}, locale=language)
            await context.add_init_script("if (top === self) localStorage.setItem('padiem.chat.locale', '%s')" % language[:2])
            page = await context.new_page()
            faults: list[str] = []
            page.on("pageerror", lambda error: faults.append(str(error)))

            async def signed_in(route):
                await route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))

            await context.route("**/api/auth/status*", signed_in)
            try:
                await page.goto(origin + "/" + query)
                await page.wait_for_selector("#messageInput")
                await page.wait_for_timeout(1200)
                await scene(page)
                assert faults == []
            finally:
                await browser.close()
                server.should_exit = True
                await serving

    asyncio.run(asyncio.wait_for(go(), timeout=150))


async def ask(page, text=ASK):
    await page.fill("#messageInput", text)
    await page.click("#sendButton")


async def answered(page, text=FOUND):
    await page.wait_for_function(
        "text => [...document.querySelectorAll('.assistant-message .assistant-content')].at(-1).textContent.includes(text)",
        arg=text, timeout=30000)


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
