"""PC 차례를 실제 화면에서 본다. 화면, 채팅 길, 엔진, 저장소가 실제 것이고 모델과 PC만 대역이다."""
from __future__ import annotations

import asyncio
import json
import sys

import pytest

pytest.importorskip("playwright.async_api")
from playwright.async_api import async_playwright  # noqa: E402
import uvicorn  # noqa: E402

from _support.engine_over_loopback import OWNER  # noqa: E402
from _support.pc_choice_rig import FOUND  # noqa: E402

ASK = "내 PC의 D드라이브 목록 보여줘"
SIGNED_IN = {"ok": True, "ready": True, "authenticated": True, "history_ready": True, "project_files_ready": True,
             "user": {"name": "시험 사용자", "email": "tester@example.com"},
             "shared_login_enabled": True, "shared_session_present": True}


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


__all__ = ["ASK", "answered", "ask", "look", "signed_in_everywhere"]
