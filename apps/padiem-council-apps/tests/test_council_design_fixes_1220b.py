# -*- coding: utf-8 -*-
"""#10192 의원3종 디자인 회차 수리 (1~4).

1·3·4 는 Playwright 헤드리스 390·1024·1280·1440 실측, 2 는 Node 하네스.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from test_8778_design_fix2 import StaticHandler

APP_ROOT = Path(__file__).resolve().parents[1]
COUNCIL_JS = APP_ROOT / "static" / "council-app.js"
HARNESS_JS = APP_ROOT / "tests" / "_council_harness.js"
PORT = 9472

LONG_SPEECH_NAME = (
    "축사_다솜동 주민자치위원회 송년회 및 주민화합 한마음 축제 기념식_2026-12-20.txt"
)
VERY_LONG_SPEECH_NAME = (
    "축사_지역주민과함께하는아주긴행사이름을가진행사및축제개최기념식을위한특별한날_2026-12-20.txt"
)
PC_TOGGLE_COPY = "PC 글 참고 열기"
OLD_PC_NOTE = "PADIEM PC 연결 프로그램으로"


def _run(scenario: str) -> dict:
    node = shutil.which("node")
    assert node, "node runtime is required"
    completed = subprocess.run(
        [node, str(HARNESS_JS), str(COUNCIL_JS), scenario],
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(APP_ROOT), timeout=60, check=False,
    )
    assert completed.stdout.strip(), completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["ok"] is True, result
    assert result["scenario"] == scenario, result
    return result["observation"]


# ── 2: 활동집 표시 기호 정리 · 대조 안내 위치 (하네스) ───────────────────────


def test_activity_book_cleanup_runs_before_and_after_factcheck_and_note_is_below_body():
    obs = _run("book_cleanup_1220b")
    success = obs["success"]
    cleaned_draft = (
        "1. 책 제목 후보\n"
        "다솜동 활동집\n"
        "· 첫째 항목\n"
        "· 둘째 항목\n"
        "본문은 그대로 강조입니다."
    )
    cleaned_checked = (
        "1. 책 제목 후보\n"
        "고친 활동집\n"
        "· 고친 항목\n"
        "· 고친 둘째\n"
        "고친 본문"
    )
    assert success["output"] == cleaned_checked, success["output"]
    # #10641: 화면 숫자는 AI 가 말한 수가 아니라 실제로 달라진 문장 수다(4곳).
    assert success["fact"] == "원문과 대조해 4곳을 고쳤습니다", success
    # 대조 전 초안도 정리되어 두 번째 요청으로 간다(원문·규칙은 그대로).
    assert "1. 책 제목 후보\n다솜동 활동집\n· 첫째 항목\n· 둘째 항목\n본문은 그대로 강조입니다." in success["prompt2"], success["prompt2"]
    assert "###" not in success["prompt2"] and "**" not in success["prompt2"], success["prompt2"]
    assert "---" not in success["prompt2"], success["prompt2"]
    assert "초안의 각 문장이 원문에 근거가 있는지 확인하라." in success["prompt2"]
    assert "고친 초안 전체를 먼저 쓰고, 마지막 줄에 '고친 곳: N' 을 쓴다." in success["prompt2"]
    # 활동집 요청 글과 사실 확인 규칙은 바뀌지 않는다.
    assert "원본 기록에 없는 사건, 날짜, 발언을 사실처럼 추가하지 마세요" in obs["bookPrompt"]
    assert "본문만 쓴다" not in obs["bookPrompt"]
    assert "원본 기록에 없는 사건, 날짜, 발언을 사실처럼 추가하지 마세요" in success["prompt1"]
    assert "본문만 쓴다" not in success["prompt1"]
    # 대조 안내는 결과 본문 아래에 있다.
    assert success["factCheckIndex"] > success["outputIndex"] >= 0, success["order"]
    assert success["factResultIndex"] > success["factCheckIndex"], success["order"]
    # 대조 실패 때도 초안은 정리된 채 남고 안내는 본문 아래에 있다.
    failure = obs["failure"]
    assert failure["output"] == cleaned_draft, failure["output"]
    assert failure["fact"] == "원문 대조를 하지 못했습니다. 사실관계를 직접 확인해 주세요", failure
    assert failure["factCheckIndex"] > failure["outputIndex"] >= 0, failure["order"]
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs


# ── 브라우저 공통 서버·모의 로그인 ───────────────────────────────────────────


@pytest.fixture(scope="module")
def url():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{PORT}/apps/council/"
    server.shutdown()
    server.server_close()


def _saved_files() -> list[dict]:
    return [
        {
            "id": "s1", "name": LONG_SPEECH_NAME, "media_type": "text/plain",
            "doc_kind": "speech", "content_chars": 356,
            "created_at": "2026-12-19T15:30:00Z", "updated_at": "2026-12-19T15:30:00Z",
        },
        {
            "id": "s2", "name": VERY_LONG_SPEECH_NAME, "media_type": "text/plain",
            "doc_kind": "speech", "content_chars": 588,
            "created_at": "2026-12-19T16:30:00Z", "updated_at": "2026-12-19T16:30:00Z",
        },
    ]


def _open(browser, url, *, width, files=None):
    height = 844 if width <= 620 else 900
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        locale="ko-KR", timezone_id="Asia/Seoul", reduced_motion="reduce",
    )
    ctx.add_init_script("localStorage.removeItem('padiem-council-tool')")
    records = list(files or [])

    def mock(route):
        request = route.request
        method = request.method
        path = request.url.split("?", 1)[0].split("://", 1)[-1].partition("/")[2]
        if path == "api/chat/stream":
            body = (
                "data: " + json.dumps({"delta": "초안 본문입니다."}, ensure_ascii=False)
                + '\n\nevent: done\ndata: {"done":true}\n\n'
            )
            route.fulfill(status=200, content_type="text/event-stream", body=body)
            return
        if path == "api/auth/status":
            data = {"authenticated": True, "member_grade": "max",
                    "user": {"name": "시험"}, "methods": {"password": True, "google": False}}
        elif path == "api/account/model-selection":
            data = {"allowed_tiers": ["free", "plus", "pro", "max"],
                    "restorable_tier": "max", "default_tier": "max"}
        elif path == "api/projects":
            data = {"projects": [{"id": "test-council", "name": "의원3종"}]}
        elif path == "api/projects/test-council/files":
            if method == "POST":
                body = json.loads(request.post_data or "{}")
                data = {"file": {"id": "new", "name": body.get("name", ""),
                                 "content_chars": len(body.get("text", ""))}}
            else:
                data = {"files": records}
        elif path.startswith("api/projects/test-council/files/"):
            fid = path.split("/")[-1]
            found = next((f for f in records if f["id"] == fid), None)
            text = "회의 일시: 2026-12-01T10:00\n\n원문 내용"
            data = {"file": {"id": fid, "name": found["name"] if found else "기록.txt",
                             "content": text, "text": text}}
        elif path == "api/pc/pairings":
            data = {"links": []}
        else:
            data = {"ok": True, "items": []}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(data, ensure_ascii=False))

    ctx.route("**/api/**", mock)
    page = ctx.new_page()
    page.set_default_timeout(8000)
    page.goto(url, wait_until="load")
    page.wait_for_timeout(350)
    return ctx, page


def _open_tool(page, tool):
    form = page.locator("#council" + tool.capitalize() + "Form")
    if form.count() and form.is_visible():
        return
    card = page.locator(f"#council-{tool} .council-card-select")
    if card.count() and card.is_visible():
        card.click()
    else:
        nav = page.locator(f'#councilToolNav [data-nav="{tool}"]')
        if nav.count() and nav.is_visible():
            nav.click()
        else:
            page.locator(f'.council-nav [data-nav="{tool}"]').first.click()
    page.wait_for_timeout(400)


# ── 1: 1280·1024·1440 로그인(Max) 맨 위 줄 한 줄 유지 ────────────────────────


def test_topbar_brand_and_account_stay_one_line_logged_in_max(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            widths = (390, 1024, 1280, 1440)
            search_widths = {}
            for width in widths:
                ctx, page = _open(browser, url, width=width)
                try:
                    _open_tool(page, "speech")
                    page.evaluate("window.scrollTo(0, 0)")
                    page.wait_for_timeout(150)
                    m = page.evaluate("""() => {
                      const r = e => { const b = e.getBoundingClientRect();
                        return {left: b.left, right: b.right, top: b.top, bottom: b.bottom,
                                width: b.width, height: b.height}; };
                      const lines = e => {
                        if (!e) return 0;
                        const range = document.createRange();
                        range.selectNodeContents(e);
                        return Array.from(range.getClientRects()).filter(x => x.width > 0).length;
                      };
                      const brand = document.querySelector('.council-brand-name');
                      const auth = document.querySelector('#councilAuthAction');
                      const topbar = document.querySelector('.council-topbar');
                      const searchWrap = document.querySelector('.council-tool-search-wrap');
                      const csBrand = getComputedStyle(brand);
                      const csAuth = getComputedStyle(auth);
                      const visibleKids = Array.from(topbar.children)
                        .filter(e => e.offsetWidth || e.offsetHeight || e.getClientRects().length)
                        .map(e => ({cls: e.className, rect: r(e)}));
                      return {
                        width: window.innerWidth,
                        display: getComputedStyle(topbar).display,
                        scrollWidth: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
                        topbarScrollWidth: topbar.scrollWidth, topbarClientWidth: topbar.clientWidth,
                        brandLines: lines(brand), authLines: lines(auth),
                        brandWhiteSpace: csBrand.whiteSpace, brandShrink: csBrand.flexShrink,
                        authWhiteSpace: csAuth.whiteSpace, authShrink: csAuth.flexShrink,
                        brand: r(brand), auth: r(auth), topbar: r(topbar),
                        search: r(searchWrap), kids: visibleKids,
                      };
                    }""")
                    assert m["width"] == width, (width, m)
                    assert m["brandLines"] == 1, (width, m)
                    assert m["authLines"] == 1, (width, m)
                    assert m["brandWhiteSpace"] == "nowrap" and m["brandShrink"] == "0", (width, m)
                    assert m["authWhiteSpace"] == "nowrap" and m["authShrink"] == "0", (width, m)
                    assert m["brand"]["height"] <= 30, (width, m)
                    assert m["auth"]["height"] <= 46, (width, m)
                    assert m["scrollWidth"] <= width, (width, m)
                    assert m["topbarScrollWidth"] <= m["topbarClientWidth"] + 1, (width, m)
                    for kid in m["kids"]:
                        if kid["cls"] != "council-nav" and kid["rect"]["width"] > 0:
                            assert kid["rect"]["left"] >= -0.5 and kid["rect"]["right"] <= width + 0.5, (width, kid, m)
                    if width == 390:
                        assert m["display"] == "grid", m
                        assert m["search"]["width"] == 0, m
                    else:
                        assert m["search"]["width"] > 0, (width, m)
                        search_widths[width] = m["search"]["width"]
                finally:
                    ctx.close()
            assert search_widths[1024] <= search_widths[1280] <= search_widths[1440], search_widths
            assert search_widths[1024] < search_widths[1440], search_widths
        finally:
            browser.close()


# ── 3: 저장 목록 390 긴 이름 · 날짜 한 덩어리 · 두 줄 말줄임 + title ─────────


def test_saved_list_390_keeps_date_whole_and_clamps_long_title_with_title_attr(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for width in (390, 1024, 1280, 1440):
                ctx, page = _open(browser, url, width=width, files=_saved_files())
                try:
                    _open_tool(page, "speech")
                    page.locator("#councilSpeechSaved .council-saved-open").first.wait_for(state="visible")
                    page.wait_for_timeout(150)
                    m = page.evaluate("""() => {
                      const r = e => { const b = e.getBoundingClientRect();
                        return {left: b.left, right: b.right, top: b.top, bottom: b.bottom,
                                width: b.width, height: b.height}; };
                      const buttons = Array.from(document.querySelectorAll('#councilSpeechSaved .council-saved-open'));
                      return {
                        width: window.innerWidth,
                        scrollWidth: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
                        rows: buttons.map(b => {
                          const title = b.querySelector('.council-saved-title');
                          const date = b.querySelector('.council-saved-date');
                          const count = b.querySelector('.council-saved-count');
                          const csB = getComputedStyle(b);
                          const csT = title ? getComputedStyle(title) : null;
                          const csD = date ? getComputedStyle(date) : null;
                          return {
                            titleAttr: b.getAttribute('title'), titleText: title ? title.textContent : null,
                            titleAttr2: title ? title.getAttribute('title') : null,
                            label: b.innerText, dateText: date ? date.textContent : null,
                            countText: count ? count.textContent : null,
                            wordBreak: csB.wordBreak, titleWordBreak: csT ? csT.wordBreak : null,
                            dateWhiteSpace: csD ? csD.whiteSpace : null,
                            titleDisplay: csT ? csT.display : null,
                            lineClamp: csT ? (csT.webkitLineClamp || csT.getPropertyValue('-webkit-line-clamp')) : null,
                            titleOverflow: csT ? csT.overflow : null,
                            titleTextOverflow: csT ? csT.textOverflow : null,
                            titleRect: title ? r(title) : null, titleScrollH: title ? title.scrollHeight : null,
                            titleClientH: title ? title.clientHeight : null,
                            titleLineHeight: csT ? parseFloat(csT.lineHeight) : null,
                            dateRect: date ? r(date) : null, dateLineHeight: csD ? parseFloat(csD.lineHeight) : null,
                            btn: r(b),
                          };
                        }),
                      };
                    }""")
                    assert m["width"] == width, (width, m)
                    assert m["scrollWidth"] <= width, (width, m)
                    assert len(m["rows"]) == 2, (width, m)
                    expected_titles = [
                        VERY_LONG_SPEECH_NAME.removeprefix("축사_").replace(".txt", "").replace("_2026-12-20", ""),
                        LONG_SPEECH_NAME.removeprefix("축사_").replace(".txt", "").replace("_2026-12-20", ""),
                    ]
                    expected_files = [VERY_LONG_SPEECH_NAME, LONG_SPEECH_NAME]
                    for idx, row in enumerate(m["rows"]):
                        assert row["titleAttr"] == expected_files[idx], (width, row)
                        assert row["titleText"] == expected_titles[idx], (width, row)
                        assert row["titleAttr2"] == expected_files[idx], (width, row)
                        assert row["dateText"] == "2026-12-20", (width, row)
                        assert row["countText"] == ("588자" if idx == 0 else "356자"), (width, row)
                        assert row["wordBreak"] == "keep-all", (width, row)
                        assert row["titleWordBreak"] == "keep-all", (width, row)
                        assert row["dateWhiteSpace"] == "nowrap", (width, row)
                        assert row["dateRect"]["height"] <= row["dateLineHeight"] * 1.5 + 1, (width, row)
                        assert row["btn"]["right"] <= width + 0.5, (width, row)
                        if width <= 620:
                            assert row["lineClamp"] == "2", (width, row)
                            assert row["titleOverflow"] == "hidden", (width, row)
                            assert row["titleTextOverflow"] == "ellipsis", (width, row)
                            assert row["titleRect"]["height"] <= row["titleLineHeight"] * 2 + 2, (width, row)
                            assert row["titleScrollH"] > row["titleClientH"], (width, row)
                finally:
                    ctx.close()
        finally:
            browser.close()


# ── 4: 390 PC 안내 접힌 한 줄 · 펼치면 기존 내용 · 1280 그대로 ──────────────


def test_pc_reference_box_collapses_on_390_and_stays_open_on_desktop(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for width in (390, 1024, 1280, 1440):
                ctx, page = _open(browser, url, width=width)
                try:
                    tools = ("speech", "sns", "meeting") if width == 390 else ("speech",)
                    for tool in tools:
                        _open_tool(page, tool)
                        page.evaluate("window.scrollTo(0, 0)")
                        page.wait_for_timeout(200)
                        form = page.locator("#council" + tool.capitalize() + "Form")
                        toggle = form.locator(".council-pc-ref-toggle")
                        box = form.locator(".council-pc-ref")
                        if width == 390:
                            assert toggle.count() == 1 and toggle.is_visible(), (width, tool)
                            assert toggle.inner_text().strip() == PC_TOGGLE_COPY, (width, tool, toggle.inner_text())
                            assert toggle.get_attribute("aria-expanded") == "false", (width, tool)
                            assert not box.is_visible(), (width, tool)
                            toggle.click()
                            page.wait_for_timeout(200)
                            assert toggle.get_attribute("aria-expanded") == "true", (width, tool)
                            assert box.is_visible(), (width, tool)
                            assert OLD_PC_NOTE in box.inner_text(), (width, tool, box.inner_text())
                            toggle.click()
                            page.wait_for_timeout(200)
                            assert toggle.get_attribute("aria-expanded") == "false", (width, tool)
                            assert not box.is_visible(), (width, tool)
                            if tool == "speech":
                                gen = page.locator("#councilSpeechGenerate").bounding_box()
                                assert gen is not None and gen["y"] + gen["height"] <= 844, (width, tool, gen)
                        else:
                            assert not toggle.is_visible(), (width, tool)
                            assert box.is_visible(), (width, tool)
                            assert OLD_PC_NOTE in box.inner_text(), (width, tool)
                finally:
                    ctx.close()
        finally:
            browser.close()
