"""서버가 쓴 목록을 실제 화면에서 본다. 이름은 글자 그대로이고 링크나 굵은 글씨가 되지 않는다."""
from __future__ import annotations

import pytest

from _support.pc_choice_rig import DESK, Member
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from _support.pc_screen import ASK, answered, ask, look, signed_in_everywhere  # noqa: F401
from test_261226_pc_plain_listing import DONE, FILES, FOLDERS, PLAIN, page as listing

pytestmark = pytest.mark.no_model
PC = "DESK-01 · 사무실 큰 책상"
LAST = ".assistant-message .assistant-content"
SPACED = [" 앞칸.txt", "a  b.txt", "<b>x</b>.html", "&amp;.txt", "~~a~~.txt", "$x$ $$y$$.txt", "https-www.example.com", "😀 사진.png"]
TICKS = ["`코드`.txt", "```", "a`b ``c.txt"]


@pytest.mark.parametrize("width, language, words", [
    (1280, "ko-KR", ("모두", "폴더", "파일")), (390, "ko-KR", ("모두", "폴더", "파일")), (390, "en-US", ("in total", "Folders", "Files"))])
@pytest.mark.parametrize("ticks", [[], TICKS], ids=["names", "code-marks"])
def test_names_are_read_as_they_are(monkeypatch, tmp_path, width, language, words, ticks):
    member = Member(monkeypatch, tmp_path, names={DESK: PC}, on=[DESK], steps=[DONE])
    names = [*FOLDERS, *FILES, *SPACED, *ticks]
    member.model.choice, member.results = ("files_list", PLAIN), {"list": listing(files=[*FILES, *SPACED, *ticks])}

    async def seen(page):
        await answered(page, "가.txt")
        last = page.locator(LAST).last
        shown = await last.evaluate("node => node.textContent")
        places, at = [], 0
        for name in names:
            at = shown.find(name, at)
            assert at >= 0, name
            at += len(name)
            places.append(at)
        assert PC in shown and all(word in shown for word in words)
        assert await last.locator("a, b, del, em, .katex, script, img").count() == 0
        assert await page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0
        if not ticks:
            assert await last.locator("li code").all_text_contents() == names
            for row in await last.locator("li code").all():
                box = await row.bounding_box()
                assert box["x"] >= 0 and box["x"] + box["width"] <= width

    async def scene(page):
        await ask(page, ASK)
        await seen(page)
        await page.wait_for_timeout(400)
        await page.locator(LAST).last.evaluate("node => node.scrollIntoView({block: 'start'})")
        await page.screenshot(path=tmp_path / "list.png")
        await page.reload()
        await page.wait_for_timeout(1500)
        if await page.locator(LAST).count() == 0:
            talk = member.db.execute("SELECT id FROM conversations").fetchone()["id"]
            await page.evaluate("id => window.PadiemChatConversationOpener.open(id)", talk)
        await seen(page)

    look(member, scene, width=width, language=language)
    assert member.prompts == [] and member.model.calls == 1


@pytest.mark.parametrize("name, result, words", [
    ("empty", listing([], []), "비어 있어요"),
    ("more", listing(files=[f"{number:02}.txt" for number in range(47)], total=120, has_more=True), "이어서 보여 줘")])
def test_empty_and_more_are_told(monkeypatch, tmp_path, name, result, words):
    member = Member(monkeypatch, tmp_path, names={DESK: PC}, on=[DESK], steps=[DONE])
    member.model.choice, member.results = ("files_list", PLAIN), {"list": result}

    async def scene(page):
        await ask(page, ASK)
        await answered(page, words)
        await page.wait_for_timeout(400)
        await page.screenshot(path=tmp_path / (name + ".png"))

    look(member, scene, width=390, language="ko-KR")
    assert member.prompts == []
