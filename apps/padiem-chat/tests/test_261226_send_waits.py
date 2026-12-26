"""질문을 보내기 전의 읽기에 답이 오지 않아도 질문이 갇히지 않는다. 화면과 채팅 길은 실제 것이다."""
from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("playwright.async_api")

from _support.answer_end_rig import STOP, Turn, WHOLE  # noqa: E402
from _support.pc_screen import answered, ask, look, signed_in_everywhere  # noqa: E402, F401

SENT = "요청을 전달했어요"
UNSENT = "질문을 아직 보내지 못했어요. 취소하면 다시 보낼 수 있어요"
CANCELLED = "질문을 보내기 전에 취소했어요. ‘다시 만들기’를 누르면 보낼 수 있어요."
ACCOUNT = {"ok": True, "selection": {"tier": "free"}, "restorable_tier": "free"}
ADDRESS = {"status": "**/api/auth/status*", "selection": "**/api/account/model-selection",
           "setting": "**/api/claw/skills?view=*", "search": "**/api/claw/skills?query=*"}
ANSWER = {"selection": ACCOUNT, "setting": {"ok": True, "auto_reference_enabled": True, "has_saved_skills": True},
          "search": {"ok": True, "mode": "none"}}


class Reads:
    """이름을 적은 읽기는 놓아 줄 때까지 답하지 않는다. 떠난 질문은 모두 적는다."""

    def __init__(self, *silent):
        self.silent, self.asked, self.parked, self.questions = set(silent), [], [], []

    async def attach(self, page):
        page.on("request", lambda request: "/api/chat/stream" in request.url and self.questions.append(request.post_data_json))
        for name, address in ADDRESS.items():
            await page.route(address, self._answer(name))

    def _answer(self, name):
        async def reply(route):
            self.asked.append(name)
            if name in self.silent:
                self.parked.append((name, route))
            else:
                await self._give(name, route)

        return reply

    @staticmethod
    async def _give(name, route):
        if name in ANSWER:
            await route.fulfill(status=200, content_type="application/json", body=json.dumps(ANSWER[name]))
        else:
            await route.fallback()

    async def answer_late(self):
        for name, route in self.parked:
            try:
                await self._give(name, route)
            except Exception as error:  # 화면이 이미 버린 읽기에는 답을 줄 수 없다.
                assert "abort" in str(error).lower() or "handled" in str(error).lower(), error


async def last_card(page):
    return await page.locator(".assistant-message").last.inner_text()


def screen(monkeypatch, silent, scene):
    async def play(page):
        reads = Reads(*silent)
        await reads.attach(page)
        await page.reload(wait_until="commit")
        await page.wait_for_function("() => window.PadiemTierSelection && window.PadiemSkillReference")
        if silent[0] in ("setting", "search"):
            await page.wait_for_timeout(1500)
        await scene(page, reads)

    look(Turn(monkeypatch, [WHOLE, STOP]), play)


async def held(page, reads, name):
    await ask(page, "안녕하세요")
    for _ in range(50):
        if name in reads.asked:
            break
        await asyncio.sleep(0.1)
    await page.wait_for_timeout(700)
    assert name in reads.asked and reads.questions == []


@pytest.mark.parametrize("name", list(ADDRESS))
def test_held(monkeypatch, name):
    """답 없는 읽기에서 취소하고 다시 만들면 질문은 한 번만 떠난다."""
    async def scene(page, reads):
        await held(page, reads, name)
        assert SENT not in await last_card(page)
        reads.silent.clear()
        await page.click("#cancelStreamButton")
        await page.wait_for_function("() => !document.getElementById('messageInput').disabled", timeout=3000)
        assert await page.locator(".user-message").count() == 1
        assert reads.questions == [] and CANCELLED in await page.inner_text("body")
        await page.get_by_role("button", name="다시 만들기").click()
        await answered(page, WHOLE)
        await reads.answer_late()
        await page.wait_for_timeout(700)
        assert len(reads.questions) == 1 and reads.questions[0]["messages"][-1]["content"] == "안녕하세요"
        assert await page.locator(".user-message").count() == 1

    screen(monkeypatch, [name], scene)


def test_words(monkeypatch):
    """떠나지 않은 질문은 오래 걸려도 전달했다고 말하지 않고, 떠난 뒤에는 말한다."""
    async def scene(page, reads):
        await held(page, reads, "status")
        await page.evaluate("() => { const now = Date.now; Date.now = () => now.call(Date) + 21000; }")
        await page.wait_for_timeout(600)
        card = await last_card(page)
        assert UNSENT in card and SENT not in card
        await reads.answer_late()
        await answered(page, WHOLE)
        assert len(reads.questions) == 1
        assert SENT in await page.locator(".assistant-message").last.text_content()

    screen(monkeypatch, ["status"], scene)


def test_new_chat(monkeypatch):
    """기다리는 중에 새 대화를 열면 늦은 답이 와도 앞 질문은 떠나지 않는다."""
    async def scene(page, reads):
        await held(page, reads, "status")
        await page.evaluate("() => document.getElementById('newChatButton').click()")
        await reads.answer_late()
        await page.wait_for_timeout(1200)
        assert reads.questions == [] and await page.locator(".user-message").count() == 0

    screen(monkeypatch, ["status"], scene)
