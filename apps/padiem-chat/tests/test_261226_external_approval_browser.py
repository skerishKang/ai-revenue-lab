"""승인을 기다리는 일을 실제 화면에서 찾아간다. 화면, 서버, 승인 저장소가 실제 것이다."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("playwright.async_api")
from playwright.async_api import async_playwright  # noqa: E402
import uvicorn  # noqa: E402

import locale_bundle  # noqa: E402
from _support.external_ai_rig import AI, FOLDER, OWNER, PC, ExternalAi  # noqa: E402

pytestmark = pytest.mark.no_model
WRITE = {"path": FOLDER + "/회의 요약.txt", "content": "첫 줄\n둘째 줄\n", "mode": "append"}
NOTICE, OPEN_NOTICE = "#mcpApprovalNotice", "#mcpApprovalNoticeOpen"
ITEM, MESSAGE = "#mcpGatewayApprovals > li", "#mcpGatewayApprovalMessage"
SIZES = [(1280, "ko"), (390, "ko"), (390, "en")]


def look(monkeypatch, tmp_path, scene, *, width=1280, language="ko"):
    ai = ExternalAi(monkeypatch, tmp_path)
    words = locale_bundle.keys(language)

    async def go():
        async with ai.running(), async_playwright() as pw:
            token = await ai.connect()
            ai.app.state.shared_login_flow = object()  # 함께 쓰는 로그인을 켠 곳: 돌아올 때 로그인 상태를 다시 본다
            server = uvicorn.Server(uvicorn.Config(ai.app, host="127.0.0.1", port=0, log_level="error", lifespan="off"))
            serving = asyncio.ensure_future(server.serve())
            while not server.started:
                await asyncio.sleep(0.01)
            ai.served_at("http://127.0.0.1:%d" % server.servers[0].sockets[0].getsockname()[1])
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context(viewport={"width": width, "height": 860}, locale=language)
            await context.add_init_script("if (top === self) localStorage.setItem('padiem.chat.locale', '%s')" % language)
            page = await context.new_page()
            faults: list[str] = []
            page.on("pageerror", lambda error: faults.append(str(error)))
            try:
                await scene(ai, token, page, words)
                assert faults == []
            finally:
                await browser.close()
                server.should_exit = True
                await serving

    asyncio.run(asyncio.wait_for(go(), timeout=170))


async def ask(ai, token, **more):
    return (await ai.call(token, "pc_write", {**WRITE, **more}))["approval_id"]


async def at(page, address):
    await page.goto(address)
    await page.wait_for_selector("#messageInput", state="attached")


async def focused(page):
    return await page.evaluate("() => document.activeElement.dataset.approvalId || document.activeElement.id")


async def arrived(page, number):
    await page.wait_for_function("id => document.activeElement?.dataset?.approvalId === id", arg=number, timeout=15000)


async def fits(page, width):
    assert await page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0
    for button in await page.locator(ITEM + " button").all():
        box = await button.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width


@pytest.mark.parametrize("width, language", SIZES)
def test_the_notice_leads_to_the_item_and_goes_away_with_the_answer(monkeypatch, tmp_path, width, language):
    async def scene(ai, token, page, words):
        number = await ask(ai, token)
        await at(page, ai.origin)
        await page.wait_for_selector(NOTICE + ":not([hidden])")
        assert await page.inner_text(OPEN_NOTICE) == words["mcp-approval-notice"].replace("{count}", "1")
        await page.wait_for_timeout(600)
        await page.screenshot(path=tmp_path / "notice.png")
        notice = page.get_by_role("status").filter(has=page.get_by_role("button", name=await page.inner_text(OPEN_NOTICE)))
        assert await notice.count() == 1
        await page.focus("#messageInput")
        for _ in range(80):
            await page.keyboard.press("Shift+Tab")
            if await focused(page) == OPEN_NOTICE[1:]:
                break
        assert await focused(page) == OPEN_NOTICE[1:]
        await page.keyboard.press("Enter")
        await arrived(page, number)

        said = await page.inner_text(ITEM)
        expected = [words["mcp-settings-connection"], AI, words["mcp-settings-device-asked"], PC, words["mcp-settings-tool"],
                    words["mcp-tool-pc-write"], "회의 요약.txt", FOLDER, words["mcp-settings-expires"], words["mcp-settings-approve"]]
        assert all(text in said for text in expected), (said, [text for text in expected if text not in said])
        places = [said.index(text) for text in expected]
        assert places == sorted(places), "who, which PC, what, where, until when, then the answer"
        assert "MCP" not in await page.inner_text("#mcpGatewaySettings") and "node//" not in said
        await fits(page, width)
        first = await page.locator(ITEM + " .mcp-settings-field").first.bounding_box()
        assert 56 <= first["y"] <= 860, "who asks is on screen"
        await page.screenshot(path=tmp_path / "item.png")
        assert ai.saved == [] and (await ai.gateway.get_approval(user_id=OWNER, approval_id=number))["status"] == "pending"

        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")
        await page.keyboard.press("Enter")
        await page.wait_for_function("text => document.querySelector('#mcpGatewayStatus').textContent === text", arg=words["mcp-settings-approved"])
        assert await focused(page) == number
        told = await page.locator(ITEM + " .mcp-settings-status").bounding_box()
        assert 56 <= told["y"] <= 800, "the result stands where the buttons were"
        await page.screenshot(path=tmp_path / "approved.png")
        await page.click("#advancedSettingsBack")
        await page.wait_for_timeout(300)
        assert await page.locator(NOTICE).is_hidden()
        done = await ai.finished(token, "pc_write", await ai.call(token, "pc_write", WRITE))
        assert done["status"] == "completed" and ai.on_disk() == {"회의 요약.txt": WRITE["content"]} and len(ai.saved) == 1

    look(monkeypatch, tmp_path, scene, width=width, language=language)


@pytest.mark.parametrize("width, language", SIZES)
def test_the_address_opens_its_own_item_among_others(monkeypatch, tmp_path, width, language):
    async def scene(ai, token, page, words):
        await ask(ai, token)
        second = await ai.call(token, "pc_write", {**WRITE, "content": "다른 글"})
        await at(page, second["approval_url"])
        await arrived(page, second["approval_id"])
        assert "approval" not in page.url and len(await page.locator(ITEM).all()) == 2
        await page.screenshot(path=tmp_path / "address.png")
        rows = await ai.gateway.list_approvals(user_id=OWNER)
        assert [row["status"] for row in rows] == ["pending", "pending"], "opening decides nothing"

    look(monkeypatch, tmp_path, scene, width=width, language=language)


@pytest.mark.parametrize("width, language", SIZES)
@pytest.mark.parametrize("why", ["finished", "expired", "not-found"])
def test_an_address_with_nothing_to_answer_says_so_and_shows_nothing(monkeypatch, tmp_path, width, language, why):
    async def scene(ai, token, page, words):
        number = await ask(ai, token)
        if why == "finished":
            await ai.answer(number, "deny")
        elif why == "expired":
            past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            ai.db.execute("UPDATE padiem_mcp_approvals SET expires_at=?", (past,))
        else:
            ai.db.execute("PRAGMA foreign_keys=OFF")
            ai.db.execute("UPDATE padiem_mcp_approvals SET user_id=?", ("usr_" + "b" * 32,))
        await at(page, ai.origin + "/approval/" + number)
        await page.wait_for_function("() => document.activeElement?.id === 'mcpGatewayApprovalMessage'", timeout=15000)
        assert await page.inner_text(MESSAGE) == words["mcp-approval-" + why]
        assert await page.locator(ITEM).count() == 0
        whole = await page.inner_text("body")
        assert "회의 요약" not in whole and "첫 줄" not in whole
        await page.screenshot(path=tmp_path / (why + ".png"))

    look(monkeypatch, tmp_path, scene, width=width, language=language)


@pytest.mark.parametrize("width, language", SIZES)
def test_the_external_work_group_tells_waiting_from_past(monkeypatch, tmp_path, width, language):
    async def scene(ai, token, page, words):
        number = await ask(ai, token)
        await at(page, ai.origin)
        await page.wait_for_selector(NOTICE + ":not([hidden])")
        if width < 921:
            await page.click("#mobileMenu")
        group = page.locator(".history-tool-requests")
        await group.wait_for()
        assert words["history-approval-pending"] + " 1" in await group.locator("summary").inner_text()
        await group.locator("summary").focus()
        await page.keyboard.press("Enter")
        badge = group.locator(".history-approval-badge")
        await badge.wait_for()
        await page.wait_for_timeout(400)
        await page.screenshot(path=tmp_path / "group.png")
        await group.locator(".history-approval-open").focus()
        await page.keyboard.press("Enter")
        await arrived(page, number)
        await page.locator(ITEM).get_by_role("button", name=words["mcp-settings-deny"], exact=True).click()
        await page.wait_for_function("() => !document.querySelector('.history-approval-badge, .history-approval-open, .history-approval-count')")
        assert ai.saved == []

    look(monkeypatch, tmp_path, scene, width=width, language=language)


def test_coming_back_to_the_screen_shows_a_new_wait_without_a_new_request(monkeypatch, tmp_path):
    async def scene(ai, token, page, words):
        await at(page, ai.origin)
        await page.wait_for_timeout(1500)
        assert await page.locator(NOTICE).is_hidden()
        asked: list[str] = []
        page.on("request", lambda request: asked.append(request.url.removeprefix(ai.origin)))
        back = "() => document.dispatchEvent(new Event('visibilitychange'))"
        await page.evaluate(back)
        await page.wait_for_timeout(1000)
        usual, _ = sorted(asked), asked.clear()
        assert "/api/auth/status" in usual
        number = await ask(ai, token)
        await page.evaluate(back)
        await page.wait_for_selector(NOTICE + ":not([hidden])")
        await page.wait_for_timeout(700)
        assert sorted(asked) == usual, "the wait rides on what the screen already asked"
        await page.reload()
        await page.locator(".history-tool-requests summary").click()
        await page.wait_for_selector(".history-approval-badge")
        await ai.answer(number)
        await page.evaluate(back)
        await page.wait_for_selector(NOTICE, state="hidden")
        assert await page.locator(".history-approval-badge, .history-approval-open, .history-approval-count").count() == 0

    look(monkeypatch, tmp_path, scene)


def test_an_answer_given_elsewhere_is_told_plainly(monkeypatch, tmp_path):
    async def scene(ai, token, page, words):
        number = await ask(ai, token)
        await at(page, ai.origin + "/approval/" + number)
        await arrived(page, number)
        await ai.answer(number, "deny")
        await page.locator(ITEM).get_by_role("button", name=words["mcp-settings-approve"], exact=True).click()
        await page.wait_for_function("text => document.querySelector('#mcpGatewayApprovalMessage').textContent === text",
                                     arg=words["mcp-approval-finished"])
        assert await page.locator(ITEM).count() == 0 and ai.saved == []

    look(monkeypatch, tmp_path, scene)
