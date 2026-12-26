"""외부 AI가 부탁한 저장은 회원이 한 번 승인하면 한 번만 된다. 승인하는 곳은 주소, 알림, 기록 묶음에서 바로 간다."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re

import pytest

import locale_bundle
from _support.external_ai_rig import AI, FOLDER, ExternalAi
from app import mcp_approval_pending
from app.mcp_approval_guidance import APPROVAL_MENU, APPROVAL_MENU_PATH, ATTACHMENT_APPROVAL_ANSWER, approval_instructions
from app.shared_login_flow import safe_login_return

pytestmark = pytest.mark.no_model
WRITE = {"path": FOLDER + "/요약.txt", "content": "한 줄\n", "mode": "append"}
FIRST_PAGE = "/api/conversations?kind=chat&limit=20"


def play(ai, scene):
    async def go():
        async with ai.running():
            return await scene(ai, await ai.connect())

    return asyncio.run(asyncio.wait_for(go(), timeout=150))


async def waiting(ai):
    """화면이 이미 받는 두 응답이 말하는 승인 대기."""
    page, status = (await ai.member("GET", FIRST_PAGE)).json(), (await ai.member("GET", "/api/auth/status")).json()
    assert status["authenticated"] is True
    said = [(body["pending_approvals"], body["pending_approval_id"]) for body in (page, status)]
    assert said[0] == said[1]
    return said[0]


def test_an_approved_save_happens_exactly_once(monkeypatch, tmp_path):
    ai = ExternalAi(monkeypatch, tmp_path)

    async def scene(ai, token):
        assert await waiting(ai) == (0, None)
        asked = [await ai.call(token, "pc_write", WRITE) for _ in range(3)]
        number = asked[0]["approval_id"]
        assert [one["approval_id"] for one in asked] == [number] * 3, "the same unanswered work is one question"
        assert asked[0]["approval_url"] == ai.origin + "/approval/" + number
        assert APPROVAL_MENU_PATH in asked[0]["confirmation_instructions"]
        assert await waiting(ai) == (1, number) and ai.saved == [] and ai.on_disk() == {}
        rows = (await ai.member("GET", "/api/conversations?kind=tool&limit=20")).json()["conversations"]
        assert [row["pending_approval_ids"] for row in rows] == [[number]]

        opened = await ai.member("GET", "/approval/" + number)
        assert opened.status_code == 302 and opened.headers["location"].startswith("/?approval_id=" + number)
        assert ai.saved == [] and (await waiting(ai))[0] == 1, "opening the address answers nothing"

        pressed = await asyncio.gather(ai.answer(number), ai.answer(number))
        assert sorted(reply.status_code for reply in pressed) == [200, 409] and ai.saved == []
        assert await waiting(ai) == (0, None)

        again = await asyncio.gather(*(ai.call(token, "pc_write", WRITE) for _ in range(3)))
        ran = [one for one in again if one["status"] != "confirmation_required"]
        assert len(ran) == 1
        done = await ai.finished(token, "pc_write", ran[0])
        assert done["status"] == "completed" and done["action_verification"]["status"] == "verified"
        for _ in range(2):
            assert (await ai.call(token, "pc_write", {"job_id": ran[0]["job_id"]}))["status"] == "completed"
        assert ai.on_disk() == {"요약.txt": "한 줄\n"} and len(ai.saved) == 1

        later = await ai.call(token, "pc_write", WRITE)
        other = await ai.call(token, "pc_write", {**WRITE, "content": "다른 줄\n"})
        assert later["approval_id"] != number and other["approval_id"] not in (number, later["approval_id"])
        assert ai.on_disk() == {"요약.txt": "한 줄\n"} and len(ai.saved) == 1

    play(ai, scene)


def test_a_refused_save_never_reaches_the_pc(monkeypatch, tmp_path):
    ai = ExternalAi(monkeypatch, tmp_path)

    async def scene(ai, token):
        asked = await ai.call(token, "pc_write", WRITE)
        assert (await ai.answer(asked["approval_id"], "deny")).status_code == 200
        assert await waiting(ai) == (0, None)
        next_time = await ai.call(token, "pc_write", WRITE)
        assert next_time["status"] == "confirmation_required" and next_time["approval_id"] != asked["approval_id"]

    play(ai, scene)
    assert ai.saved == []


def test_a_disconnected_ai_leaves_nothing_to_answer(monkeypatch, tmp_path):
    ai = ExternalAi(monkeypatch, tmp_path)

    async def scene(ai, token):
        number = (await ai.call(token, "pc_write", WRITE))["approval_id"]
        token_id = (await ai.member("GET", "/api/account/mcp/tokens")).json()["tokens"][0]["id"]
        assert (await ai.member("DELETE", "/api/account/mcp/tokens/" + token_id)).status_code == 200
        shown = await ai.member("GET", "/api/account/mcp/approvals/" + number)
        assert (shown.status_code, shown.json()["error"]["code"]) == (409, "mcp_approval_finished")
        assert "요약" not in shown.text and AI not in shown.text
        assert await waiting(ai) == (0, None)

    play(ai, scene)


def test_a_failed_read_says_nothing_instead_of_nothing_waits(monkeypatch, tmp_path):
    ai = ExternalAi(monkeypatch, tmp_path)

    async def broken(**_named):
        raise RuntimeError("unreadable")

    async def scene(ai, token):
        await ai.call(token, "pc_write", WRITE)
        monkeypatch.setattr(ai.gateway, "list_approvals", broken)
        for path in (FIRST_PAGE, "/api/auth/status"):
            reply = await ai.member("GET", path)
            assert reply.status_code == 200 and "pending_approvals" not in reply.json()

    play(ai, scene)
    assert mcp_approval_pending.pending_fields([]) == {"pending_approvals": 0, "pending_approval_id": None}


@pytest.mark.parametrize("away", [
    "https://example.com/", "//example.com/approval/x", "/\\example.com", "\\\\example.com", "javascript:alert(1)",
    "/approval/x\r\nLocation: https://example.com", "http:/example.com", "", None])
def test_after_login_no_address_outside_this_site_is_opened(away):
    assert safe_login_return(away) == "/"


def test_the_menu_is_named_once_and_is_the_real_one():
    words = locale_bundle.keys("ko")
    keys = ("settings-advanced-title", "pc-managed-page-ai", "mcp-settings-approvals")
    assert APPROVAL_MENU == ("설정", *(words[key] for key in keys))
    assert APPROVAL_MENU_PATH in ATTACHMENT_APPROVAL_ANSWER
    assert "approval_url" in approval_instructions(with_url=True) and "approval_url" not in approval_instructions(with_url=False)
    root = Path(__file__).resolve().parents[1]
    written = [path.name for path in (root / "app").glob("*.py") if "고급 설정 →" in path.read_text(encoding="utf-8")]
    assert written == [], "the server composes the path from one list of names"
    for page in ("help.html", "help-tutorials/07-external-ai-connect.html"):
        text = re.sub(r"<[^>]+>|\s+", " ", (root / "static" / page).read_text(encoding="utf-8"))
        paths = re.findall(r"설정 → 고급 설정[^.,에]*", text)
        assert paths and all(APPROVAL_MENU_PATH.startswith(path.strip()) for path in paths), paths
        assert APPROVAL_MENU_PATH in text and "MCP" not in text


def test_member_words_for_this_screen_are_plain():
    for language in ("ko", "en"):
        shown = {key: text for key, text in locale_bundle.keys(language).items() if key.startswith(("mcp-", "history-approval"))}
        assert shown and not [key for key, text in shown.items() if "MCP" in text]
    assert json.dumps(APPROVAL_MENU, ensure_ascii=False)
