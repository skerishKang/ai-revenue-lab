# -*- coding: utf-8 -*-
"""이슈 #10167 의원3종 휴대폰 회차 수리 (A~F).

A·F 는 Playwright 헤드리스로 360·390·1280 실측, B·C·D·E 는 Node 하네스.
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
PORT = 9471

BODY_ONLY_LINE = (
    "본문만 쓴다. 굵게 표시 기호(**)·제목 표시·작성 설명('작성 결과', '남은 일')을 쓰지 않는다."
)
PLAIN_LINE = "굵게 표시 기호(**)와 작성 설명('작성 결과', '남은 일')을 쓰지 않는다."
LONG_EVENT = "지역주민과함께하는아주긴행사이름을가진행사및축제개최기념식"


def _run(scenario: str, env_extra: dict | None = None) -> dict:
    node = shutil.which("node")
    assert node, "node runtime is required"
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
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


# ── B: 초안 정리 · 요청 글 한 줄 ──────────────────────────────────────────────


def test_B_prompts_carry_body_only_line_and_results_drop_markers_and_notes():
    obs = _run("draft_cleanup")
    expected = (
        "축사(안)\n\n"
        "존경하는 주민 여러분, 반갑습니다.\n\n"
        "남은 일은 본문 가운데 문단입니다."
    )
    for tool in ("speech", "sns", "meeting"):
        line = BODY_ONLY_LINE if tool == "speech" else PLAIN_LINE
        assert line in obs[tool]["prompt"], tool
        assert obs[tool]["output"] == expected, (tool, obs[tool]["output"])
    # 짝이 맞는 **만 빼고, 홀로 남은 **는 건드리지 않는다.
    assert obs["loneMarker"] == "본문 굵게 그리고 **한쪽만", obs
    # SNS(제목·본문·해시태그)와 회의 정리(번호 항목)는 '본문만·제목 표시 금지'를 받지 않는다.
    assert BODY_ONLY_LINE not in obs["sns"]["prompt"] and BODY_ONLY_LINE not in obs["meeting"]["prompt"]
    # 활동집 요청 글에는 본문 전용 줄을 넣지 않고 기존 사실 확인 규칙을 지킨다.
    assert BODY_ONLY_LINE not in obs["bookPrompt"], obs["bookPrompt"]
    assert "원본 기록에 없는 사건, 날짜, 발언을 사실처럼 추가하지 마세요" in obs["bookPrompt"]
    assert "선택한 기록에 있는 사실만 쓸 것" in obs["bookPrompt"]
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs


# ── C: 생성 중 경과 초 ───────────────────────────────────────────────────────


def test_C_generation_button_and_notice_tick_seconds_and_stop():
    obs = _run("generation_clock")
    assert obs["speech"]["start"] == {
        "button": "생성 중… 0초", "notice": "생성 중… 0초",
        "active": 1, "intervalMs": 1000,
    }, obs["speech"]
    assert obs["speech"]["one"] == {"button": "생성 중… 1초", "notice": "생성 중… 1초"}, obs
    assert obs["speech"]["twelve"] == {"button": "생성 중… 12초", "notice": "생성 중… 12초"}, obs
    done = obs["speech"]["done"]
    assert done["button"] == "초안 생성", done
    assert done["notice"] == "초안이 준비됐습니다", done
    assert done["tone"] == "success", done
    assert done["active"] == 0 and len(done["cleared"]) == 1, done
    # 끝난 뒤 늦게 불린 콜백은 단추·안내줄을 되돌리지 않는다.
    assert obs["speech"]["stopped"] == {
        "button": "초안 생성", "notice": "초안이 준비됐습니다",
    }, obs["speech"]
    for tool, original in (("sns", "생성"), ("meeting", "요약 생성")):
        row = obs[tool]
        assert row["start"]["button"] == "생성 중… 0초", (tool, row)
        assert row["start"]["notice"] == "생성 중… 0초", (tool, row)
        assert row["start"]["active"] == 1, (tool, row)
        assert row["one"] == {"button": "생성 중… 1초", "notice": "생성 중… 1초"}, (tool, row)
        assert row["done"] == {"button": original, "active": 0}, (tool, row)
        assert row["stopped"]["button"] == original, (tool, row)
    assert obs["pageErrors"] == [], obs


# ── D: 저장 목록 현지 날짜 ───────────────────────────────────────────────────


def test_D_saved_dates_use_browser_timezone_asia_seoul_after_utc_15():
    obs = _run("saved_dates", {"TZ": "Asia/Seoul"})
    assert obs["seoulHour"] == 0 and obs["timezoneOffset"] == -540, obs
    assert obs["speechLabels"] == [
        "축사_날짜 검증 · 2026-12-20 · 2자",
        "축사_날짜 경계 · 2026-12-19 · 2자",
        "축사_작성시각 · 2026-12-20 · 2자",
    ], obs["speechLabels"]
    assert obs["snsLabels"] == ["SNS_블로그_날짜 검증 · 2026-12-20 · 2자"], obs["snsLabels"]
    assert obs["pageErrors"] == [], obs


# ── E: 다시 연 원고는 원래 파일 이름으로 저장 기본값 ─────────────────────────


def test_E_reopened_manuscripts_keep_original_filename_and_show_same_name_choice():
    obs = _run("reopen_save_name")
    speech_name = "축사_원래행사_2026-12-01.txt"
    assert obs["speechOpen"]["body"] == "원래 축사 본문", obs
    assert obs["speechChoice"]["shown"] is True, obs
    assert obs["speechChoice"]["filename"] == speech_name, obs
    assert obs["speechChoice"]["filenameTitle"] == speech_name, obs
    assert obs["speechChoice"]["asNewLabel"] == "새 이름으로 저장 (축사_원래행사_2026-12-01 (2).txt)", obs
    assert obs["speechCancel"] is True, obs
    assert obs["speechAfterCancel"] == [
        speech_name, "SNS_블로그_원래행사_2026-12-01.txt", "원래 회의.txt",
    ], obs
    # 새로 생성한 초안은 다시 폼에서 만든 이름으로 저장된다.
    assert obs["speechAfterNewGeneration"][-1] == "축사_새 행사_2026-12-02.txt", obs

    sns_name = "SNS_블로그_원래행사_2026-12-01.txt"
    assert obs["snsOpen"]["body"] == "원래 SNS 본문", obs
    assert obs["snsChoice"]["shown"] is True, obs
    assert obs["snsChoice"]["filename"] == sns_name, obs
    assert obs["snsChoice"]["asNewLabel"] == "새 이름으로 저장 (SNS_블로그_원래행사_2026-12-01 (2).txt)", obs
    assert obs["snsCancel"] is True, obs
    assert obs["snsAfterCancel"][:3] == [
        speech_name, sns_name, "원래 회의.txt",
    ], obs

    assert obs["meetingOpen"]["title"] == "원래 회의", obs
    assert obs["meetingChoice"]["shown"] is True, obs
    assert obs["meetingChoice"]["filename"] == "원래 회의.txt", obs
    assert obs["meetingChoice"]["asNewLabel"] == "새 이름으로 저장 (원래 회의 (2).txt)", obs
    assert obs["meetingCancel"] is True, obs
    assert obs["pageErrors"] == [] and obs["alerts"] == [], obs


# ── A·F: Playwright 헤드리스 실측 ─────────────────────────────────────────────


@pytest.fixture(scope="module")
def url():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{PORT}/apps/council/"
    server.shutdown()
    server.server_close()


def _speech_files(count: int) -> list[dict]:
    return [
        {
            "id": f"s{i}", "name": f"축사_지역주민과함께하는아주긴행사이름_{i:02d}_2026-12-20.txt",
            "media_type": "text/plain", "doc_kind": "speech", "content_chars": 170 + i,
            "created_at": "2026-12-19T15:30:00Z", "updated_at": "2026-12-19T15:30:00Z",
        }
        for i in range(count)
    ]


def _open_council(browser, url, *, width, files, conflict=False):
    ctx = browser.new_context(
        viewport={"width": width, "height": 900 if width > 500 else 844},
        locale="ko-KR", reduced_motion="reduce",
    )
    ctx.add_init_script("localStorage.removeItem('padiem-council-tool')")
    records = list(files)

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
            data = {"authenticated": True, "member_grade": "pro",
                    "user": {"name": "시험"}, "methods": {"password": True, "google": False}}
        elif path == "api/account/model-selection":
            data = {"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"}
        elif path == "api/projects":
            data = {"projects": [{"id": "test-council", "name": "의원3종"}]}
        elif path == "api/projects/test-council/files":
            if method == "POST":
                existing = records[0] if records else {"id": "old", "name": "이전.txt"}
                if conflict:
                    route.fulfill(
                        status=409, content_type="application/json",
                        body=json.dumps({"error": {"code": "name_taken", "existing": existing}},
                                        ensure_ascii=False),
                    )
                    return
                body = json.loads(request.post_data or "{}")
                data = {"file": {"id": "new", "name": body.get("name", ""),
                                 "content_chars": len(body.get("text", ""))}}
            else:
                data = {"files": records}
        elif path.startswith("api/projects/test-council/files/"):
            fid = path.split("/")[-1]
            found = next((f for f in records if f["id"] == fid), None)
            name = found["name"] if found else "원고.txt"
            data = {"file": {"id": fid, "name": name, "content": "저장된 본문입니다."}}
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


def test_A_save_choice_shrinks_inside_card_without_overflow_and_cancel_clicks(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for width in (360, 390, 1280):
                # #10246 3: 결과 종이가 800px 로 넓어져 1280 에서도 이름이 넘치도록
                # 행사 이름을 두 배 길게 넣고, 같은 이름의 기존 파일을 둔다
                # (말줄임 보호 검사는 그대로 유지).
                long_event = LONG_EVENT + LONG_EVENT
                existing = f"축사_{long_event}_2026-12-20.txt"
                files = [{
                    "id": "s0", "name": existing, "media_type": "text/plain",
                    "doc_kind": "speech", "content_chars": 10,
                    "updated_at": "2026-12-19T15:30:00Z",
                }]
                ctx, page = _open_council(browser, url, width=width, files=files, conflict=True)
                try:
                    page.locator("#council-speech .council-card-select").click()
                    page.wait_for_timeout(250)
                    page.locator("#councilSpeechForm [name=event]").fill(long_event)
                    page.evaluate(
                        "document.querySelector('#councilSpeechForm [name=date]').value='2026-12-20'"
                    )
                    page.locator("#councilSpeechGenerate").click()
                    page.locator("#councilSpeechResult:not([hidden])").wait_for()
                    page.wait_for_function(
                        "document.querySelector('#councilSpeechGenerate').getAttribute('aria-busy') === 'false'"
                    )
                    page.locator("#councilSpeechSave").click()
                    choice = page.locator(".council-save-choice")
                    choice.wait_for(state="visible")
                    m = page.evaluate("""() => {
                      const r = (e) => { const b = e.getBoundingClientRect();
                        return {left: b.left, right: b.right, top: b.top, bottom: b.bottom,
                                width: b.width, height: b.height}; };
                      const box = document.querySelector('.council-save-choice');
                      const asNew = document.querySelector('.council-save-as-new');
                      const cancel = document.querySelector('.council-save-cancel');
                      const nameSpan = document.querySelector('.council-save-file-name');
                      const result = document.querySelector('#councilSpeechResult');
                      const cs = getComputedStyle(asNew);
                      const ns = getComputedStyle(nameSpan);
                      return {
                        innerWidth: window.innerWidth,
                        scrollWidth: Math.max(document.documentElement.scrollWidth,
                                              document.body.scrollWidth),
                        box: r(box), asNew: r(asNew), cancel: r(cancel), result: r(result),
                        fileName: r(nameSpan),
                        asNewStyle: {minWidth: cs.minWidth, textOverflow: cs.textOverflow,
                                     whiteSpace: cs.whiteSpace, overflow: cs.overflow},
                        asNewClient: asNew.clientWidth, asNewScroll: asNew.scrollWidth,
                        asNewTitle: asNew.getAttribute('title'),
                        fileNameTitle: nameSpan.getAttribute('title'),
                        nameStyle: {textOverflow: ns.textOverflow, whiteSpace: ns.whiteSpace,
                                    overflow: ns.overflow},
                        cancelText: cancel.textContent.trim(),
                        boxText: box.textContent,
                      };
                    }""")
                    assert m["innerWidth"] == width, (width, m)
                    assert m["scrollWidth"] <= width, (width, m)
                    assert m["result"]["right"] <= width + 0.5, (width, m)
                    assert m["box"]["left"] >= -0.5 and m["box"]["right"] <= width + 0.5, (width, m)
                    assert m["asNew"]["left"] >= m["box"]["left"] - 0.5, (width, m)
                    assert m["asNew"]["right"] <= m["box"]["right"] + 0.5, (width, m)
                    assert m["asNew"]["width"] <= m["box"]["width"], (width, m)
                    assert m["asNewStyle"]["minWidth"] == "0px", (width, m)
                    assert m["asNewStyle"]["textOverflow"] == "ellipsis", (width, m)
                    assert m["asNewStyle"]["whiteSpace"] == "nowrap", (width, m)
                    assert m["asNewScroll"] > m["asNewClient"], (width, m)
                    assert m["asNewTitle"].endswith(" (2).txt"), (width, m)
                    assert m["fileNameTitle"] == existing, (width, m)
                    assert m["nameStyle"]["textOverflow"] == "ellipsis", (width, m)
                    assert m["nameStyle"]["whiteSpace"] == "nowrap", (width, m)
                    assert m["fileName"]["right"] <= m["box"]["right"] + 0.5, (width, m)
                    assert m["cancel"]["left"] >= -0.5 and m["cancel"]["right"] <= width + 0.5, (width, m)
                    assert m["cancel"]["width"] > 0 and m["cancel"]["height"] >= 44, (width, m)
                    assert m["cancelText"] == "취소", (width, m)
                    cancel_btn = page.locator(".council-save-cancel")
                    assert cancel_btn.is_visible(), width
                    cancel_btn.click()
                    assert page.locator(".council-save-choice").count() == 0, width
                    assert page.locator("#councilSpeechOutput").input_value() == "초안 본문입니다.", width
                finally:
                    ctx.close()
        finally:
            browser.close()


def test_F_feedback_button_bottom_clearance_on_mobile_and_last_row_clickable(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for width in (360, 390, 1280):
                ctx, page = _open_council(browser, url, width=width, files=_speech_files(12))
                try:
                    page.locator("#council-speech .council-card-select").click()
                    page.locator("#councilSpeechSaved .council-saved-open").first.wait_for(state="visible")
                    more = page.locator("#councilSpeechSaved .council-saved-more")
                    if more.count():
                        more.click()
                    page.locator(".pf-cfb-open").wait_for(state="visible")
                    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                    page.wait_for_timeout(100)
                    m = page.evaluate("""() => {
                      const r = (e) => { const b = e.getBoundingClientRect();
                        return {left: b.left, right: b.right, top: b.top, bottom: b.bottom,
                                width: b.width, height: b.height}; };
                      const widget = document.querySelector('.pf-cfb-open');
                      const rows = document.querySelectorAll('#councilSpeechSaved .council-saved-item');
                      const last = rows[rows.length - 1];
                      const lastBtn = last ? last.querySelector('.council-saved-open') : null;
                      const footer = document.querySelector('.council-footer');
                      const footerBottom = footer.getBoundingClientRect().bottom + window.scrollY;
                      const hit = lastBtn ? (() => {
                        const b = r(lastBtn);
                        const el = document.elementFromPoint((b.left + b.right) / 2,
                                                             (b.top + b.bottom) / 2);
                        return {x: (b.left + b.right) / 2, y: (b.top + b.bottom) / 2,
                                cls: el ? String(el.className || '') : ''};
                      })() : null;
                      return {
                        innerWidth: window.innerWidth,
                        innerHeight: window.innerHeight,
                        scrollWidth: Math.max(document.documentElement.scrollWidth,
                                              document.body.scrollWidth),
                        widget: r(widget),
                        lastRow: last ? r(last) : null,
                        lastBtn: lastBtn ? r(lastBtn) : null,
                        hit,
                        bottomGap: document.documentElement.scrollHeight - footerBottom,
                        rowCount: rows.length,
                      };
                    }""")
                    assert m["innerWidth"] == width, (width, m)
                    assert m["scrollWidth"] <= width, (width, m)
                    assert m["widget"]["height"] >= 44, (width, m)
                    assert m["rowCount"] == 12, (width, m)
                    if width <= 767:
                        inset = m["innerHeight"] - m["widget"]["bottom"]
                        required = m["widget"]["height"] + inset
                        assert m["bottomGap"] >= required, (width, m)
                        # 마지막 줄과 떠 있는 단추가 겹치지 않는다.
                        row, widget = m["lastRow"], m["widget"]
                        overlap = not (
                            row["right"] <= widget["left"] or row["left"] >= widget["right"]
                            or row["bottom"] <= widget["top"] or row["top"] >= widget["bottom"]
                        )
                        assert not overlap, (width, m)
                        assert "pf-cfb-open" not in m["hit"]["cls"], (width, m)
                    last = page.locator("#councilSpeechSaved .council-saved-open").last
                    last.click()
                    notice = page.locator("#councilSpeechNotice")
                    notice.wait_for(state="visible")
                    assert "를 열었습니다." in notice.inner_text(), (width, notice.inner_text())
                finally:
                    ctx.close()
        finally:
            browser.close()
