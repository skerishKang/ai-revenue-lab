# -*- coding: utf-8 -*-
"""#10246 의원3종 디자인 회차 수리 (1~4).

1 는 Node 하네스(홑별표 정리: 결과·저장·hwpx·docx·txt·옛 원고 열기),
2·3·4 는 Playwright 헤드리스 390·1024·1280·1440 실측.
"""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from test_8778_design_fix2 import StaticHandler

APP_ROOT = Path(__file__).resolve().parents[1]
COUNCIL_JS = APP_ROOT / "static" / "council-app.js"
HARNESS_JS = APP_ROOT / "tests" / "_council_harness.js"
PORT = 9473

OLD_BOOK_RAW = (
    "1. *근거 기록: 기록.txt* 예전 활동집\n\n"
    "*강조* 문장과 3*4 계산, 3 * 4 곱셈, * 홀로 별표와 *짝없는 별표\n"
    "- 목록 항목"
)
# #10344 1: 본문은 기록 줄 없이, 제목 줄 앞의 빈 줄 없이 시작한다. "근거 기록:" 줄은 확인할 곳으로 간다.
OLD_BOOK_BODY = (
    "강조 문장과 3*4 계산, 3 * 4 곱셈, * 홀로 별표와 *짝없는 별표\n"
    "· 목록 항목"
)


def _run(scenario: str) -> dict:
    node = shutil.which("node")
    assert node, "node runtime is required"
    env = os.environ.copy()
    env["TZ"] = "Asia/Seoul"
    completed = subprocess.run(
        [node, str(HARNESS_JS), str(COUNCIL_JS), scenario],
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(APP_ROOT), env=env, timeout=60, check=False,
    )
    assert completed.stdout.strip(), completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["ok"] is True, result
    assert result["scenario"] == scenario, result
    return result["observation"]


def _zip_part(detail: dict, part: str) -> str:
    assert detail["details"] and detail["details"][0]["bytes"], detail
    blob = base64.b64decode(detail["details"][0]["bytes"])
    assert len(blob) > 100, detail
    with zipfile.ZipFile(io.BytesIO(blob)) as bundle:
        return bundle.read(part).decode("utf-8")


def _assert_cleaned_export(bundle: dict, expected_phrases: list[str], forbidden: list[str]) -> None:
    for part, inner in (("hwpx", "Contents/section0.xml"), ("docx", "word/document.xml")):
        detail = bundle[part]
        assert detail["names"] and detail["names"][0].endswith((".hwpx" if part == "hwpx" else ".docx")), detail
        xml = _zip_part(detail, inner)
        for phrase in expected_phrases:
            assert phrase in xml, (part, phrase, xml[:400])
        for text in forbidden:
            assert text not in xml, (part, text)


# ── 1: 활동집 홑별표 정리 (하네스) ───────────────────────────────────────────


def test_book_single_asterisk_cleaned_in_result_save_hwpx_docx_txt_and_old_reopen_is_display_only():
    obs = _run("design_fixes_1222_book_stars")
    old_clean = obs["oldCleaned"]
    cleaned_draft = obs["cleanedDraft"]
    cleaned_checked = obs["cleanedChecked"]
    assert obs["oldRaw"] != old_clean

    # 옛 저장본 열기: 화면 표시만 정리하고 저장 파일 자체는 건드리지 않는다.
    reopened = obs["reopened"]
    assert reopened["output"] == OLD_BOOK_BODY, reopened["output"]
    assert reopened["resultHidden"] is False, reopened
    assert reopened["storedText"] == OLD_BOOK_RAW, reopened["storedText"]
    assert reopened["fileMutations"] == [], reopened["fileMutations"]

    # 열기만 한 상태의 내려받기(.txt/.hwpx/.docx)도 정리된 글.
    rd = obs["reopenDownloads"]
    assert rd["storedAfter"] == OLD_BOOK_RAW, rd["storedAfter"]
    assert rd["txt"]["names"][0].endswith(".txt"), rd["txt"]
    assert rd["txt"]["textBlob"] == OLD_BOOK_BODY, rd["txt"]["textBlob"]
    old_phrases = [
        "강조 문장과 3*4 계산, 3 * 4 곱셈, * 홀로 별표와 *짝없는 별표",
        "· 목록 항목",
    ]
    _assert_cleaned_export(rd, old_phrases, ["*근거 기록", "근거 기록:", "*강조*", "**", "###"])

    # 옛 원고를 다시 저장: 정리된 글이 새 파일로 저장되고 옛 파일은 그대로.
    saved = obs["reopenedSaved"]
    assert saved["oldStoredText"] == OLD_BOOK_RAW, saved
    old_names = {"활동집 - 2026년 10월 예전 원고.txt"}
    new_books = [b for b in saved["books"] if b["name"] not in old_names]
    assert len(new_books) == 1, saved["books"]
    assert new_books[0]["text"] == OLD_BOOK_BODY, new_books

    # 새로 생성: 초안 정리본이 대조 요청으로 가고, 대조본도 정리되어 결과·저장에 남는다.
    generated = obs["generated"]
    assert generated["output"] == cleaned_checked, generated["output"]
    # #10641: 화면 숫자는 AI 가 말한 수가 아니라 실제로 달라진 문장 수다(4곳).
    assert generated["fact"] == "원문과 대조해 4곳을 고쳤습니다", generated
    assert cleaned_draft in generated["prompt2"], generated["prompt2"]
    assert "*강조*" not in generated["prompt2"] and "**" not in generated["prompt2"]
    assert "3*4*5" in generated["prompt2"] and "* 홀로 별표" in generated["prompt2"]
    generated_saved = obs["generatedSaved"]
    assert len(generated_saved["saved"]) == 1, generated_saved
    assert generated_saved["saved"][0]["doc_kind"] == "book", generated_saved
    assert generated_saved["saved"][0]["text"] == cleaned_checked, generated_saved
    assert OLD_BOOK_RAW in {b["text"] for b in generated_saved["allBooks"]}
    assert OLD_BOOK_BODY in {b["text"] for b in generated_saved["allBooks"]}

    # 내려받기 .txt/.hwpx/.docx 모두 정리된 글.
    gd = obs["genDownloads"]
    assert gd["txt"]["names"][0].endswith(".txt"), gd["txt"]
    assert gd["txt"]["textBlob"] == cleaned_checked, gd["txt"]["textBlob"]
    gen_phrases = [
        "고친 근거 기록 고친 활동집",
        "고친 강조 문장과 3*4 계산, 3 * 4 곱셈, 3*4*5 계산, * 홀로 별표",
        "· 고친 목록",
        "· 고친 둘째",
        "*짝없는 별표",
    ]
    # 제목 줄("고친 근거 기록 …")은 본문이므로 낱말 자체는 허용하고, "근거 기록:" 줄 형식만 막는다(#10344 1).
    _assert_cleaned_export(gd, gen_phrases, ["*고친", "*근거 기록", "근거 기록:", "*강조*", "**", "###"])
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs


# ── 브라우저 공통 서버·모의 API ──────────────────────────────────────────────


@pytest.fixture(scope="module")
def url():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{PORT}/apps/council/"
    server.shutdown()
    server.server_close()


def _records() -> list[dict]:
    return [
        {
            "id": "m1", "name": "회의기록1.txt", "media_type": "text/plain",
            "doc_kind": "meeting", "content_chars": 40,
            "created_at": "2026-12-20T10:00:00Z", "updated_at": "2026-12-20T10:00:00Z",
        },
        {
            "id": "b1", "name": "활동집 - 2026년 10월 예전 원고.txt", "media_type": "text/plain",
            "doc_kind": "book", "content_chars": len(OLD_BOOK_RAW),
            "created_at": "2026-12-20T10:00:00Z", "updated_at": "2026-12-20T10:00:00Z",
        },
    ]


def _open(browser, url, *, width, signed=True):
    height = 844 if width <= 620 else 900
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        locale="ko-KR", timezone_id="Asia/Seoul", reduced_motion="reduce",
    )
    ctx.add_init_script("localStorage.removeItem('padiem-council-tool')")
    records = _records() if signed else []

    def mock(route):
        request = route.request
        method = request.method
        path = request.url.split("?", 1)[0].split("://", 1)[-1].partition("/")[2]
        if path == "api/chat/stream":
            body = (
                "data: " + json.dumps({"delta": "초안 본문입니다.\n\n두 번째 문단입니다."}, ensure_ascii=False)
                + '\n\nevent: done\ndata: {"done":true}\n\n'
            )
            route.fulfill(status=200, content_type="text/event-stream", body=body)
            return
        if path == "api/auth/status":
            if signed:
                data = {"authenticated": True, "member_grade": "max",
                        "user": {"name": "시험"}, "methods": {"password": True, "google": False}}
            else:
                data = {"authenticated": False, "methods": {"password": True, "google": False}}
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
            if fid == "b1":
                text = OLD_BOOK_RAW
            else:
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
    if page.locator("html.council-in-workspace").count():
        mob = page.locator(f'#councilToolNav [data-nav="{tool}"]')
        if mob.count() and mob.is_visible():
            mob.click()
        else:
            page.locator(f'.council-nav [data-nav="{tool}"]').first.click()
    else:
        page.locator(f"#council-{tool} .council-card-select").click()
    page.locator("#council" + tool.capitalize() + "Form").wait_for(state="visible", timeout=8000)
    page.wait_for_timeout(350)


_ORDER_JS = r"""
(selector) => {
  const root = document.querySelector(selector);
  const els = [...root.querySelectorAll('button, input, textarea, select, [tabindex]')].filter((el) => {
    if (el.disabled) return false;
    if (el.tagName === 'INPUT' && el.type === 'hidden') return false;
    if (el.tabIndex < 0) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none';
  });
  const rows = els.map((el) => {
    const r = el.getBoundingClientRect();
    return {key: el.id || el.name || String(el.className || el.tagName), top: r.top, left: r.left};
  });
  const bad = [];
  for (let i = 1; i < rows.length; i += 1) {
    const a = rows[i - 1], b = rows[i];
    if (b.top + 4 < a.top || (Math.abs(b.top - a.top) <= 4 && b.left < a.left - 4)) {
      bad.push([a.key, b.key]);
    }
  }
  return {count: rows.length, bad};
}
"""

_RECT_JS = r"""
(selectors) => {
  const out = {};
  for (const s of selectors) {
    const e = document.querySelector(s);
    if (!e) { out[s] = null; continue; }
    const b = e.getBoundingClientRect();
    const cs = getComputedStyle(e);
    out[s] = {left: b.left, top: b.top, right: b.right, bottom: b.bottom,
              width: b.width, height: b.height, display: cs.display, inner: e.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight),
              cols: cs.gridTemplateColumns, wordBreak: cs.wordBreak, overflowWrap: cs.overflowWrap};
  }
  out.scrollWidth = Math.max(document.documentElement.scrollWidth, document.body.scrollWidth);
  out.vw = window.innerWidth;
  out.vh = window.innerHeight;
  return out;
}
"""


def _rects(page, selectors):
    return page.evaluate(_RECT_JS, selectors)


def _wait_result(page, tool):
    page.wait_for_function(
        """(tool) => {
          const r = document.getElementById('council' + tool + 'Result');
          const b = document.getElementById('council' + tool + 'Generate');
          return r && !r.hidden && b && b.getAttribute('aria-busy') === 'false';
        }""",
        arg=tool.capitalize(),
        timeout=8000,
    )
    page.wait_for_timeout(120)


# ── 2: 활동집 본문 낱말 단위 줄바꿈 (390·1280) ───────────────────────────────


def test_activity_book_body_uses_keep_all_and_breaks_long_tokens_at_390_and_1280(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for width in (390, 1280):
                ctx, page = _open(browser, url, width=width)
                try:
                    _open_tool(page, "meeting")
                    page.locator("#councilMeetingTabBook").click()
                    row = page.locator("#councilMeetingArchive .council-book-open").first
                    row.wait_for(state="visible")
                    row.click()
                    page.locator("#councilBookResult:not([hidden])").wait_for()
                    page.wait_for_timeout(150)
                    m = _rects(page, ["#councilBookOutput", "#councilBookResult"])
                    ta = m["#councilBookOutput"]
                    paper = m["#councilBookResult"]
                    assert m["vw"] == width, (width, m)
                    assert m["scrollWidth"] <= width, (width, m)
                    assert page.locator("#councilBookOutput").input_value() == OLD_BOOK_BODY, width
                    assert ta["wordBreak"] == "keep-all", (width, ta)
                    assert ta["overflowWrap"] == "anywhere", (width, ta)
                    assert ta["left"] >= -0.5 and ta["right"] <= width + 0.5, (width, ta)
                    assert paper["left"] >= 0 and paper["right"] <= width + 0.5, (width, paper)
                    # 긴 영문 주소 토큰도 본문 상자 밖으로 넘치지 않는다.
                    long_tok = page.evaluate("""() => {
                      const ta = document.querySelector('#councilBookOutput');
                      const old = ta.value;
                      ta.value = '서울특별시 영등포구 의사당대로 1 https://example.invalid/' + 'a'.repeat(140) + ' 끝';
                      ta.dispatchEvent(new Event('input'));
                      const out = {scrollW: ta.scrollWidth, clientW: ta.clientWidth};
                      ta.value = old;
                      return out;
                    }""")
                    assert long_tok["clientW"] > 0, (width, long_tok)
                    assert long_tok["scrollW"] <= long_tok["clientW"] + 1, (width, long_tok)
                finally:
                    ctx.close()
        finally:
            browser.close()


# ── 3: 넓은 화면 2열 폼·폭·결과 줄 길이·탭 순서 ──────────────────────────────


def test_wide_editors_use_two_columns_keep_result_line_length_and_tab_order(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for width in (1024, 1280, 1440):
                ctx, page = _open(browser, url, width=width)
                try:
                    # 축사
                    _open_tool(page, "speech")
                    page.locator("#councilSpeechMore summary").click()
                    page.wait_for_timeout(150)
                    m = _rects(page, [
                        "#councilSpeechForm", "#councilSpeechForm [name=event]",
                        "#councilSpeechForm [name=audience]", "#councilSpeechForm [name=author]",
                        "#councilSpeechForm [name=length]", "#councilSpeechForm [name=date]",
                        "#councilSpeechForm [name=place]", "#councilSpeechForm [name=message]",
                        "#councilSpeechForm [name=emphasis]", "#councilSpeechForm [name=style]",
                    ])
                    form = m["#councilSpeechForm"]
                    assert m["vw"] == width and m["scrollWidth"] <= width, (width, m["scrollWidth"])
                    assert form["width"] <= 1040, (width, form)
                    if width == 1024:
                        assert form["width"] >= 900, (width, form)
                    else:
                        assert 960 <= form["width"] <= 1040, (width, form)
                    assert len(form["cols"].split()) == 2, (width, form["cols"])
                    ev, au = m["#councilSpeechForm [name=event]"], m["#councilSpeechForm [name=audience]"]
                    auth, ln = m["#councilSpeechForm [name=author]"], m["#councilSpeechForm [name=length]"]
                    assert abs(ev["top"] - au["top"]) <= 2 and au["left"] > ev["right"] - 1, (width, ev, au)
                    assert abs(auth["top"] - ln["top"]) <= 2 and ln["left"] > auth["right"] - 1, (width, auth, ln)
                    msg = m["#councilSpeechForm [name=message]"]
                    assert msg["width"] > ev["width"] * 1.6, (width, ev, msg)
                    assert abs(m["#councilSpeechForm [name=date]"]["top"] - m["#councilSpeechForm [name=place]"]["top"]) <= 2, width
                    assert m["#councilSpeechForm [name=style]"]["width"] > m["#councilSpeechForm [name=date]"]["width"] * 1.6, width
                    order = page.evaluate(_ORDER_JS, "#councilSpeechForm")
                    assert order["count"] >= 10 and order["bad"] == [], (width, order)
                    page.fill("#councilSpeechForm [name=event]", "넓은 화면 확인")
                    page.click("#councilSpeechGenerate")
                    _wait_result(page, "speech")
                    sr = _rects(page, ["#councilSpeechOutput", "#councilSpeechResult"])
                    ta, paper = sr["#councilSpeechOutput"], sr["#councilSpeechResult"]
                    assert 720 <= ta["width"] <= 800, (width, ta)
                    assert paper["width"] <= 801 and paper["left"] >= 0 and paper["right"] <= width + 0.5, (width, paper)

                    # SNS
                    _open_tool(page, "sns")
                    page.evaluate("window.scrollTo(0, 0)")
                    page.wait_for_timeout(150)
                    m = _rects(page, [
                        "#councilSnsForm", "#councilSnsForm [name=event]",
                        "#councilSnsForm [name=whenwhere]", "#councilSnsForm [name=content]",
                        "#councilSnsForm [name=memo]", "#councilSnsForm [name=audience]",
                        "#councilSnsForm [name=tone]", ".council-sns-tabs",
                        "#councilSnsPhotoBox", "#councilSnsGenerate",
                    ])
                    form = m["#councilSnsForm"]
                    assert m["vw"] == width and m["scrollWidth"] <= width, (width, m["scrollWidth"])
                    assert form["width"] <= 1040, (width, form)
                    if width == 1024:
                        assert form["width"] >= 900, (width, form)
                    else:
                        assert 960 <= form["width"] <= 1040, (width, form)
                    assert len(form["cols"].split()) == 2, (width, form["cols"])
                    ev, ww = m["#councilSnsForm [name=event]"], m["#councilSnsForm [name=whenwhere]"]
                    assert abs(ev["top"] - ww["top"]) <= 2 and ww["left"] > ev["right"] - 1, (width, ev, ww)
                    content, memo = m["#councilSnsForm [name=content]"], m["#councilSnsForm [name=memo]"]
                    assert content["width"] > ev["width"] * 1.6 and memo["width"] > ev["width"] * 1.6, (width, content, memo)
                    aud, tone = m["#councilSnsForm [name=audience]"], m["#councilSnsForm [name=tone]"]
                    assert abs(aud["top"] - tone["top"]) <= 2 and tone["left"] > aud["right"] - 1, (width, aud, tone)
                    tabs, photos, gen = m[".council-sns-tabs"], m["#councilSnsPhotoBox"], m["#councilSnsGenerate"]
                    assert tabs["width"] >= form["width"] * 0.95, (width, tabs, form)
                    assert photos["width"] >= form["width"] * 0.95, (width, photos, form)
                    assert gen["top"] >= tabs["top"] and gen["bottom"] > tabs["bottom"], (width, tabs, gen)
                    order = page.evaluate(_ORDER_JS, "#councilSnsForm")
                    assert order["count"] >= 10 and order["bad"] == [], (width, order)
                    page.fill("#councilSnsForm [name=event]", "넓은 화면 확인")
                    page.fill("#councilSnsForm [name=content]", "확인 내용")
                    page.click("#councilSnsGenerate")
                    _wait_result(page, "sns")
                    if page.locator("#councilSnsOutput").is_hidden():
                        page.click("#councilSnsEdit")
                    page.wait_for_timeout(120)
                    sr = _rects(page, ["#councilSnsOutput", "#councilSnsResult"])
                    ta, paper = sr["#councilSnsOutput"], sr["#councilSnsResult"]
                    assert 720 <= ta["width"] <= 800, (width, ta)
                    assert paper["width"] <= 801 and paper["left"] >= 0 and paper["right"] <= width + 0.5, (width, paper)

                    # 회의정리 + 활동집
                    _open_tool(page, "meeting")
                    m = _rects(page, [
                        "#councilMeetingForm", "#councilMeetingForm [name=title]",
                        "#councilMeetingForm [name=when]", "#councilMeetingForm [name=attendees]",
                        "#councilMeetingForm [name=content]",
                    ])
                    form = m["#councilMeetingForm"]
                    assert m["vw"] == width and m["scrollWidth"] <= width, (width, m["scrollWidth"])
                    assert form["width"] <= 1040 and len(form["cols"].split()) == 2, (width, form)
                    if width == 1024:
                        assert form["width"] >= 900, (width, form)
                    else:
                        assert 960 <= form["width"] <= 1040, (width, form)
                    title, when = m["#councilMeetingForm [name=title]"], m["#councilMeetingForm [name=when]"]
                    content = m["#councilMeetingForm [name=content]"]
                    assert abs(title["top"] - when["top"]) <= 2 and when["left"] > title["right"] - 1, (width, title, when)
                    assert content["width"] > title["width"] * 1.6, (width, title, content)
                    order = page.evaluate(_ORDER_JS, "#councilMeetingForm")
                    assert order["count"] >= 5 and order["bad"] == [], (width, order)
                    # #10580: the archive (and the book result) live in the 활동집 tab.
                    page.locator("#councilMeetingTabBook").click()
                    page.locator("#councilMeetingArchive .council-book-open").first.wait_for(state="visible")
                    archive = _rects(page, ["#councilMeetingArchive"])["#councilMeetingArchive"]
                    if width == 1024:
                        assert archive["width"] >= 900, (width, archive)
                    else:
                        assert 960 <= archive["width"] <= 1040, (width, archive)
                    page.locator("#councilMeetingArchive .council-book-open").first.click()
                    page.locator("#councilBookResult:not([hidden])").wait_for()
                    page.wait_for_timeout(120)
                    br = _rects(page, ["#councilBookOutput", "#councilBookResult"])
                    ta, paper = br["#councilBookOutput"], br["#councilBookResult"]
                    assert page.locator("#councilBookOutput").input_value() == OLD_BOOK_BODY, width
                    assert 720 <= ta["width"] <= 800, (width, ta)
                    assert paper["width"] <= 801 and paper["left"] >= 0 and paper["right"] <= width + 0.5, (width, paper)
                    assert br["scrollWidth"] <= width, (width, br["scrollWidth"])
                    page.locator("#councilMeetingTabNotes").click()
                    page.fill("#councilMeetingForm [name=title]", "넓은 화면 회의")
                    page.fill("#councilMeetingForm [name=content]", "회의 내용입니다.")
                    page.click("#councilMeetingGenerate")
                    _wait_result(page, "meeting")
                    mr = _rects(page, ["#councilMeetingOutput", "#councilMeetingResult"])
                    ta, paper = mr["#councilMeetingOutput"], mr["#councilMeetingResult"]
                    assert 720 <= ta["width"] <= 800, (width, ta)
                    assert paper["width"] <= 801 and paper["left"] >= 0 and paper["right"] <= width + 0.5, (width, paper)
                finally:
                    ctx.close()
        finally:
            browser.close()


def test_sns_1280x900_tone_tabs_and_generate_fit_the_first_screen(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx, page = _open(browser, url, width=1280)
        try:
            _open_tool(page, "sns")
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(200)
            m = _rects(page, [
                "#councilSnsForm", "#councilSnsForm [name=tone]", ".council-sns-tabs",
                "#councilSnsPhotoBox", "#councilSnsGenerate",
            ])
            tone = m["#councilSnsForm [name=tone]"]
            tabs = m[".council-sns-tabs"]
            gen = m["#councilSnsGenerate"]
            assert m["vw"] == 1280 and m["vh"] == 900, m
            assert m["scrollWidth"] <= 1280, m["scrollWidth"]
            assert tone["bottom"] <= 900, tone
            assert tabs["bottom"] <= 900, tabs
            assert gen["bottom"] <= 900, gen
            assert gen["top"] >= tabs["bottom"] and gen["bottom"] > tone["bottom"], (tone, tabs, gen)
            assert 960 <= m["#councilSnsForm"]["width"] <= 1040, m["#councilSnsForm"]
        finally:
            ctx.close()
            browser.close()


def test_phone_390_stays_single_column_and_forms_keep_their_width(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx, page = _open(browser, url, width=390)
        try:
            _open_tool(page, "speech")
            m = _rects(page, [
                "#councilSpeechForm", "#councilSpeechForm [name=event]",
                "#councilSpeechForm [name=audience]", "#councilSpeechForm [name=message]",
            ])
            assert m["vw"] == 390 and m["scrollWidth"] <= 390, m
            assert m["#councilSpeechForm"]["width"] <= 330, m["#councilSpeechForm"]
            ev, au = m["#councilSpeechForm [name=event]"], m["#councilSpeechForm [name=audience]"]
            assert au["top"] >= ev["bottom"] - 1, (ev, au)
            assert len(m["#councilSpeechForm"]["cols"].split()) == 1, m["#councilSpeechForm"]["cols"]

            _open_tool(page, "sns")
            m = _rects(page, [
                "#councilSnsForm", "#councilSnsForm [name=event]",
                "#councilSnsForm [name=whenwhere]", "#councilSnsForm [name=content]",
                "#councilSnsForm [name=tone]", "#councilSnsForm .council-sns-info",
            ])
            assert m["vw"] == 390 and m["scrollWidth"] <= 390, m
            assert m["#councilSnsForm"]["width"] <= 330, m["#councilSnsForm"]
            ev, ww = m["#councilSnsForm [name=event]"], m["#councilSnsForm [name=whenwhere]"]
            assert ww["top"] >= ev["bottom"] - 1, (ev, ww)
            content = m["#councilSnsForm [name=content]"]
            assert m["#councilSnsForm .council-sns-info"]["width"] == m["#councilSnsForm"]["width"] and content["width"] == ev["width"] == ww["width"] == m["#councilSnsForm .council-sns-info"]["inner"], m
            assert len(m["#councilSnsForm"]["cols"].split()) == 1, m["#councilSnsForm"]["cols"]

            _open_tool(page, "meeting")
            m = _rects(page, [
                "#councilMeetingForm", "#councilMeetingForm [name=title]",
                "#councilMeetingForm [name=when]", "#councilMeetingForm [name=content]",
            ])
            assert m["vw"] == 390 and m["scrollWidth"] <= 390, m
            assert m["#councilMeetingForm"]["width"] <= 330, m["#councilMeetingForm"]
            title, when = m["#councilMeetingForm [name=title]"], m["#councilMeetingForm [name=when]"]
            assert when["top"] >= title["bottom"] - 1, (title, when)
            assert len(m["#councilMeetingForm"]["cols"].split()) == 1, m["#councilMeetingForm"]["cols"]
        finally:
            ctx.close()
            browser.close()


# ── 4: 1280 로그인 상자·단추 폭 (390 그대로) ─────────────────────────────────


def test_login_panel_is_narrow_with_full_width_button_on_wide_screens(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for width in (390, 1024, 1280, 1440):
                # #10280: the dialog is the session-lost dialog (a visitor leaves for the
                # shared login). Its login link is now the only control in the box.
                ctx, page = _open(browser, url, width=width)
                try:
                    page.evaluate("() => window.PadiemCouncilApps.sessionLost()")
                    page.locator("#councilAuthPanel").wait_for(state="visible")
                    page.wait_for_timeout(150)
                    m = _rects(page, [
                        "#councilAuthPanel", "#councilAuthLoginLink", "#councilAuthNewTabHint",
                    ])
                    panel = m["#councilAuthPanel"]
                    btn = m["#councilAuthLoginLink"]
                    hint = m["#councilAuthNewTabHint"]
                    assert m["vw"] == width and m["scrollWidth"] <= width, (width, m["scrollWidth"])
                    assert abs(btn["width"] - hint["width"]) <= 1.5, (width, btn, hint)
                    assert abs(btn["left"] - hint["left"]) <= 1, (width, btn, hint)
                    assert panel["left"] >= 0 and panel["right"] <= width + 0.5, (width, panel)
                    assert abs((panel["left"] + panel["right"]) / 2 - width / 2) <= 1.5, (width, panel)
                    if width >= 1024:
                        assert 440 <= panel["width"] <= 480, (width, panel)
                        assert btn["width"] > 300, (width, btn)
                    else:
                        # 390: 350px 상자, 안쪽 폭을 채우는 로그인 단추.
                        assert abs(panel["width"] - 350) <= 1, (width, panel)
                        assert btn["width"] < 330, (width, btn)
                    assert btn["height"] >= 44, (width, btn)
                finally:
                    ctx.close()
        finally:
            browser.close()
