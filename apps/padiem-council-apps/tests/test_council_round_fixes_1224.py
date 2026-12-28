# -*- coding: utf-8 -*-
"""#10344 의원3종 활동집 근거·확인 글 분리와 화면 다듬기 (1~7).

- 1(글 나누기)·2(요청 글 문장)·3(SNS 날짜·장소 줄)의 문장 규칙과 분리 규칙은
  Node 하네스 장면 round_1224_pure 로 본다.
- 1(화면 자리·저장·내려받기)·3(요청 글이 실제로 나가는지)·4(기간 안내)·5·6·7 은
  Playwright 헤드리스로 본다. 응답은 경로에 붙인 가짜 AI 응답이다(운영 사이트를 쓰지 않는다).
"""
from __future__ import annotations

import http.server
import io
import json
import mimetypes
import shutil
import subprocess
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

APP_ROOT = Path(__file__).resolve().parents[1]
STATIC = APP_ROOT / "static"
THEMES = APP_ROOT.parent / "padiem-chat" / "static"
COUNCIL_JS = STATIC / "council-app.js"
HARNESS_JS = APP_ROOT / "tests" / "_council_harness.js"
PORT = 9484
BASE = "http://127.0.0.1:%d/apps/council/" % PORT
MARKERS = ("[확인할 곳]", "근거 기록", "(근거:")
SNS_LINE = "입력한 날짜와 장소를 본문에 꼭 넣으세요"

# 다른 네 모양(라이트·클래식·모던·미니멀)의 입력칸 색: 1차 수정 전 실측값 그대로.
BASELINE_FIELDS = {
    "라이트": ("rgb(231, 185, 114)", "rgb(247, 244, 238)"),
    "클래식": ("rgb(231, 185, 114)", "color(srgb 0.958588 0.919843 0.855529)"),
    "모던": ("rgb(231, 185, 114)", "rgb(247, 244, 238)"),
    "미니멀": ("rgb(231, 185, 114)", "rgb(247, 244, 238)"),
}

BOOK_ANSWER = (
    "2026 가온동 겨울 활동 기록\n\n"
    "1장. 겨울 독서 한마당 준비\n\n"
    "행사는 12월 27일 오후 2시에 주민센터 2층 강당에서 열기로 했습니다.\n"
    "근거 기록: 가온동 준비 회의.txt\n\n"
    "2장. 경로당 간담회\n\n"
    "난방비 지원 신청 기한은 12월 31일입니다 (근거: 가온동 경로당 간담회.txt).\n\n"
    "[확인할 곳]\n"
    "1장: 가온동 준비 회의.txt — 행사 일시 확인\n"
    "2장: 가온동 경로당 간담회.txt — 난방비 기한 확인"
)
FACT_ANSWER = BOOK_ANSWER + "\n\n고친 곳: 1"
BODY_TEXT = (
    "2026 가온동 겨울 활동 기록\n\n1장. 겨울 독서 한마당 준비\n\n"
    "행사는 12월 27일 오후 2시에 주민센터 2층 강당에서 열기로 했습니다.\n\n"
    "2장. 경로당 간담회\n\n난방비 지원 신청 기한은 12월 31일입니다."
)
SNS_ANSWER = "가온동 겨울 어린이 독서 한마당에 여러분을 초대합니다."
MEETINGS = [
    {"id": "m1", "name": "가온동 준비 회의.txt", "doc_kind": "meeting", "media_type": "text/plain", "country": "kr"},
    {"id": "m2", "name": "가온동 경로당 간담회.txt", "doc_kind": "meeting", "media_type": "text/plain", "country": "kr"},
]
CONTENTS = {
    "m1": "회의 일시: 2026-12-10T14:00\n\n행사 일시는 12월 27일 오후 2시로 하기로 했다.",
    "m2": "회의 일시: 2026-12-18T10:00\n\n난방비 지원 신청 기한은 12월 31일이다.",
}


# ── Node 하네스(순수 함수) ────────────────────────────────────────────────────


def _run(scenario: str) -> dict:
    node = shutil.which("node")
    assert node, "node runtime is required"
    import os
    env = os.environ.copy()
    env["TZ"] = "Asia/Seoul"
    completed = subprocess.run(
        [node, str(HARNESS_JS), str(COUNCIL_JS), scenario],
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(APP_ROOT), env=env, timeout=90, check=False,
    )
    assert completed.stdout.strip(), completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["ok"] is True, result
    assert result["scenario"] == scenario, result
    return result["observation"]


@pytest.fixture(scope="module")
def pure() -> dict:
    return _run("round_1224_pure")


def test_1_prompts_ask_for_a_check_block_and_no_names_in_the_body(pure):
    book = pure["bookPrompt"]
    assert "[확인할 곳]" in book
    assert "각 장 끝에 근거가 된 기록 파일명을 표시하세요" not in book
    assert "본문에는 기록 파일 이름" in book
    assert "다른 기록의 행사에 붙이지" in book
    fact = pure["factPrompt"]
    assert "[확인할 곳]" in fact
    assert "본문에는 기록 파일 이름" in fact
    assert "원문에 없는 분위기" in fact
    assert "고친 초안 전체를 먼저 쓰고, 마지막 줄에 '고친 곳: N' 을 쓴다." in fact
    assert "초안의 각 문장이 원문에 근거가 있는지 확인하라." in fact


def test_2_request_drops_the_invented_length_and_keeps_the_fact_rules(pure):
    book = pure["bookPrompt"]
    assert "목차 (5-8장)" not in book
    assert "200-400자" not in book
    assert "기록이 적으면" in book
    assert "분량을 채우려고 문장을 만들지 마세요" in book
    for kept in (
        "원본 기록에 없는 사건, 날짜, 발언을 사실처럼 추가하지 마세요",
        "선택한 기록에 있는 사실만 쓸 것",
        "'검토·예정'은 '검토·예정'으로 그대로 쓸 것",
    ):
        assert kept in book, kept


def test_3_sns_request_asks_for_date_and_place_only_when_they_are_filled(pure):
    for platform, row in pure["sns"].items():
        assert SNS_LINE in row["with"], platform
        assert SNS_LINE not in row["without"], platform


def test_1_split_moves_check_blocks_and_stray_notes_out_of_the_body(pure):
    split = pure["split"]
    assert split["marker"] == {
        "body": "본문 한 문단입니다.",
        "notes": [
            "1장: 가온동 준비 회의.txt — 행사 일시 확인",
            "2장: 가온동 경로당 간담회.txt — 난방비 기한 확인",
        ],
    }
    assert split["bareLine"] == {
        "body": "1장. 준비\n\n행사는 12월 27일 오후 2시로 했다.\n마무리 인사.",
        "notes": ["근거 기록: 가온동 준비 회의.txt, 가온동 경로당 간담회.txt"],
    }
    assert split["lineEnd"] == {
        "body": "행사는 2층 강당에서 열기로 했다.\n다음 간담회는 1월 초로 했다.",
        "notes": ["근거 기록: 가온동 준비 회의.txt"],
    }
    assert split["duplicate"] == {"body": "A 문단.", "notes": ["근거 기록: 가온동 준비 회의.txt"]}
    assert split["keepOther"] == {
        "body": "회의 일시(2026-12-10 오후 2시)는 그대로 둔다 (확인 필요 없음).\n(근거 없음) 표시도 남긴다.",
        "notes": [],
    }
    assert split["plain"] == {"body": "그냥 본문.\n두 번째 줄.", "notes": []}
    assert split["partial"] == {"body": "본문 한 줄.", "notes": []}
    assert split["partialFull"] == {"body": "본문 한 줄.", "notes": ["1장: 가온동 준비 회의.txt — 날짜"]}


# ── Playwright(가짜 AI 응답·가짜 저장소) ──────────────────────────────────────


class _StaticHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/apps/council", "/apps/council/"):
            target = STATIC / "index.html"
        elif path.startswith("/apps/council/static/"):
            target = STATIC / path.partition("/static/")[2]
        elif path in ("/padiem-tokens.css", "/padiem-themes.css"):
            target = THEMES / path.lstrip("/")
        else:
            self.send_error(404)
            return
        if not target.is_file():
            self.send_error(404)
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_1_split_survives_other_shapes_of_the_answer(pure):
    split = pure["split"]
    assert split["innerParen"] == {"body": "장소는 강당이다.", "notes": ["근거 기록: 가온동 준비 회의 (2).txt"]}
    assert split["bareMark"] == {"body": "본문 한 줄.", "notes": ["1장: 가온동 준비 회의.txt — 날짜"]}
    kept = "확인할 곳: 주차장 두 곳을 다음 회의에서 정한다."
    assert split["markInSentence"] == {"body": kept, "notes": []}


def test_1_old_books_with_a_short_evidence_line_are_split_too(pure):
    row = pure["split"]["oldLine"]
    assert row["body"] == "1장 본문.\n근거: 지방자치법 제28조", "파일 이름이 없는 근거 줄은 본문이다"
    assert row["notes"] == ["근거 기록: 가온동 준비 회의.txt, 가온동 경로당 간담회.txt"]


def test_drafts_that_go_out_forbid_invented_facts_and_side_remarks(pure):
    facts = "입력한 내용에 없는 단체·사람 이름, 숫자, 날짜, 있었던 일을 지어내지 마세요."
    assert facts in pure["speech"]
    for platform, row in pure["sns"].items():
        for prompt in row.values():
            assert facts in prompt, platform
            assert "게시글에 올릴 글만 쓰세요." in prompt, platform
    assert "secret-name.jpg" not in pure["blogPhoto"]
    assert "첨부 사진: 1장" in pure["blogPhoto"]
    assert "'주요 발언' 부분을 통째로 빼고" in pure["bookPrompt"]


def test_1_the_checked_answer_never_leaves_its_count_line_or_loses_the_checks(pure):
    merge = pure["merge"]
    assert merge["countBeforeMark"] == {"body": "고친 본문.", "notes": ["1장: 기록.txt — 날짜"], "count": 3}
    assert merge["noNotes"] == {"body": "고친 본문.", "notes": ["첫 확인 글"], "count": 0}
    assert merge["empty"] == {"body": "첫 초안", "notes": ["첫 확인 글"], "count": 0}


@pytest.fixture(scope="module")
def url():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), _StaticHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield BASE
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


def _sse(text: str) -> str:
    return "data: " + json.dumps({"delta": text}, ensure_ascii=False) + '\n\nevent: done\ndata: {"done":true}\n\n'


def _mock(route, state: dict) -> None:
    req = route.request
    path = req.url.split("?", 1)[0].split("://", 1)[-1].partition("/")[2]
    raw = req.post_data or ""
    if path == "api/chat/stream":
        state["prompts"].append(raw)
        if "[초안]" in raw:
            if state["fact_status"] != 200:
                route.fulfill(status=state["fact_status"], content_type="application/json",
                              body='{"error":{"code":"upstream"}}')
                return
            answer = state["fact"]
        elif "다음은 사용자가 선택한 활동 기록 본문입니다" in raw:
            answer = state["book"]
        else:
            answer = state["sns"]
        route.fulfill(status=200, content_type="text/event-stream", body=_sse(answer))
        return
    if path == "api/site-feedback":
        state["feedback"].append(raw)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"feedback": {"id": "sf_test_1224"}}))
        return
    data: dict = {}
    if path == "api/auth/status":
        data = {"authenticated": True, "member_grade": "pro", "user": {"name": "시험"},
                "methods": {"password": True, "google": False}}
    elif path == "api/account/model-selection":
        data = {"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"}
    elif path == "api/projects":
        data = {"projects": [{"id": "test-council", "name": "의원3종"}]}
    elif path == "api/projects/test-council/files":
        if req.method == "POST":
            saved = json.loads(raw or "{}")
            state["saves"].append(saved)
            state["counter"] += 1
            fid = "saved-%d" % state["counter"]
            record = {"id": fid, "name": saved.get("name", ""), "doc_kind": saved.get("doc_kind", ""),
                      "media_type": "text/plain", "country": "kr",
                      "content_chars": len(saved.get("text", ""))}
            state["records"].append(record)
            state["contents"][fid] = saved.get("text", "")
            data = {"file": record}
        else:
            data = {"files": state["records"]}
    elif path.startswith("api/projects/test-council/files/"):
        fid = path.rsplit("/", 1)[-1]
        found = next((f for f in state["records"] if f["id"] == fid), {"name": "원고.txt"})
        data = {"file": {"id": fid, "name": found["name"], "content": state["contents"].get(fid, "")}}
    route.fulfill(status=200, content_type="application/json", body=json.dumps(data, ensure_ascii=False))


def _open(browser, *, width: int, meetings=None, extra=None, contents=None):
    ctx = browser.new_context(
        viewport={"width": width, "height": 900 if width > 500 else 844},
        locale="ko-KR", timezone_id="Asia/Seoul", reduced_motion="reduce",
    )
    ctx.add_init_script("localStorage.removeItem('padiem-council-tool')")
    state = {
        "records": [dict(r) for r in (MEETINGS if meetings is None else meetings)] + [dict(r) for r in (extra or [])],
        "contents": dict(CONTENTS if contents is None else contents),
        "saves": [], "prompts": [], "feedback": [], "counter": 0,
        "book": BOOK_ANSWER, "fact": FACT_ANSWER, "fact_status": 200, "sns": SNS_ANSWER,
    }
    ctx.route("**/api/**", lambda route: _mock(route, state))
    page = ctx.new_page()
    return ctx, page, state


def _tool(page, url: str, tool: str) -> None:
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_load_state("networkidle")
    page.locator('button.council-card-select[data-tool="%s"]' % tool).first.click()
    page.wait_for_timeout(300)


def _check_all(page) -> None:
    page.evaluate(
        "() => document.querySelectorAll('.council-book-check').forEach((cb) => {"
        " cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true})); })"
    )


def _generate_book(page) -> str:
    _check_all(page)
    page.locator("#councilBookGenerate").click()
    page.wait_for_function(
        "() => { const o = document.querySelector('#councilBookOutput');"
        " const b = document.querySelector('#councilBookGenerate');"
        " return !!o && o.value.trim().length > 0 && !!b && !b.disabled; }",
        timeout=15000,
    )
    page.wait_for_timeout(150)
    return page.locator("#councilBookOutput").input_value()


def _notes_text(page) -> str:
    notes = page.locator("#councilBookNotes")
    return notes.inner_text() if notes.count() and notes.is_visible() else ""


# ── 1: 활동집 결과 · 확인할 곳 · 저장 · 내려받기 · 대조 실패 · 다시 열기 · 닫기 ─────────


def test_1_result_holds_only_the_body_and_the_checks_sit_below_it(browser, url):
    ctx, page, _state = _open(browser, width=1280)
    try:
        _tool(page, url, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: records and draft sit in the 활동집 tab
        out = _generate_book(page)
        for marker in MARKERS:
            assert marker not in out, (marker, out)
        notes = page.locator("#councilBookNotes")
        assert notes.is_visible(), "the check block must be visible after the draft"
        text = notes.inner_text()
        assert "확인할 곳 (문서에는 들어가지 않습니다)" in text, text
        assert "행사 일시 확인" in text and "난방비 기한 확인" in text, text
        below = page.evaluate(
            "() => { const r = document.querySelector('#councilBookResult');"
            " const n = document.querySelector('#councilBookNotes');"
            " return !!n && !r.contains(n) && (r.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0; }"
        )
        assert below, "the check block must sit below the result area"
    finally:
        ctx.close()


def test_1_saved_and_downloaded_copies_hold_the_body_only(browser, url):
    ctx, page, state = _open(browser, width=1280)
    try:
        _tool(page, url, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: records and draft sit in the 활동집 tab
        out = _generate_book(page)
        page.locator("#councilBookSave").click()
        page.wait_for_timeout(500)
        books = [s for s in state["saves"] if s.get("doc_kind") == "book"]
        assert len(books) == 1, state["saves"]
        assert books[0]["text"] == out, books[0]["text"]
        for marker in MARKERS:
            assert marker not in books[0]["text"], marker
        with page.expect_download(timeout=20000) as dl:
            page.locator("#councilBookDownloadHwpx").click()
        with zipfile.ZipFile(io.BytesIO(open(dl.value.path(), "rb").read())) as bundle:
            xml = "".join(bundle.read(n).decode("utf-8", "ignore")
                          for n in bundle.namelist() if n.endswith(".xml"))
        for marker in MARKERS:
            assert marker not in xml, marker
        assert "2026 가온동 겨울 활동 기록" in xml
    finally:
        ctx.close()


def test_1_when_the_fact_check_fails_the_first_draft_is_split_the_same_way(browser, url):
    ctx, page, state = _open(browser, width=1280)
    try:
        state["fact_status"] = 500
        _tool(page, url, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: records and draft sit in the 활동집 tab
        out = _generate_book(page)
        for marker in MARKERS:
            assert marker not in out, (marker, out)
        assert "행사 일시 확인" in _notes_text(page), _notes_text(page)
        assert "원문 대조를 하지 못했습니다" in page.locator("#councilBookFactResult").inner_text()
    finally:
        ctx.close()


def test_1_reopening_an_old_book_drops_the_previous_notes_and_shows_its_own_stray_notes(browser, url):
    old_text = "옛 활동집 제목\n\n1장. 준비\n\n행사를 열기로 했다.\n근거 기록: 가온동 준비 회의.txt"
    book = {"id": "b1", "name": "활동집 - 옛 활동집.txt", "doc_kind": "book",
            "media_type": "text/plain", "country": "kr", "content_chars": len(old_text)}
    ctx, page, _state = _open(browser, width=1280, extra=[book],
                              contents={**CONTENTS, "b1": old_text})
    try:
        _tool(page, url, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: records and draft sit in the 활동집 tab
        _generate_book(page)
        assert "행사 일시 확인" in _notes_text(page)
        page.locator("button.council-book-open").first.click()
        page.wait_for_timeout(300)
        out = page.locator("#councilBookOutput").input_value()
        assert "근거 기록" not in out, out
        notes = _notes_text(page)
        assert notes.endswith("근거 기록: 가온동 준비 회의") and ".txt" not in notes, notes
        assert "행사 일시 확인" not in notes, notes
    finally:
        ctx.close()


def test_1_a_new_generation_clears_the_previous_checks(browser, url):
    ctx, page, state = _open(browser, width=1280)
    try:
        _tool(page, url, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: records and draft sit in the 활동집 tab
        _generate_book(page)
        assert "행사 일시 확인" in _notes_text(page)
        state["book"] = "짧은 본문입니다."
        state["fact"] = "짧은 본문입니다.\n\n고친 곳: 0"
        _generate_book(page)
        assert _notes_text(page) == "", _notes_text(page)
    finally:
        ctx.close()


def test_1_leaving_the_tool_and_coming_back_keeps_the_checks(browser, url):
    ctx, page, _state = _open(browser, width=1280)
    try:
        _tool(page, url, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: records and draft sit in the 활동집 tab
        _generate_book(page)
        assert "행사 일시 확인" in (checks := _notes_text(page))
        page.locator("#councilBack").click()
        page.wait_for_timeout(300)
        page.locator('button.council-card-select[data-tool="meeting"]').first.click()
        page.wait_for_timeout(600)
        assert _notes_text(page) == checks
    finally:
        ctx.close()


# ── 3: SNS 요청 글에 날짜·장소 줄(입력했을 때만) ──────────────────────────────────


@pytest.mark.parametrize("tab", ["블로그", "페이스북", "인스타그램"])
def test_3_sns_request_asks_for_the_date_and_place_only_when_filled(browser, url, tab):
    ctx, page, state = _open(browser, width=1280)
    try:
        _tool(page, url, "sns")
        page.locator("#councilSnsForm input[name=event]").fill("가온동 겨울 어린이 독서 한마당")
        page.locator("#councilSnsForm textarea[name=content]").fill("그림책 읽기와 나눔 시간을 준비했습니다.")
        page.locator("#councilSnsForm input[name=whenwhere]").fill("2026-12-27 오후 2시, 가온동 주민센터 2층 강당")
        if tab != "블로그":
            page.locator(".council-sns-tab", has_text=tab).first.click()
        page.locator("#councilSnsGenerate").click()
        page.wait_for_timeout(600)
        assert state["prompts"], "the SNS request must be sent"
        assert SNS_LINE in state["prompts"][-1], state["prompts"][-1][:300]
        page.locator("#councilSnsForm input[name=whenwhere]").fill("")
        page.locator("#councilSnsGenerate").click()
        page.wait_for_timeout(600)
        assert SNS_LINE not in state["prompts"][-1], state["prompts"][-1][:300]
    finally:
        ctx.close()


# ── 4: 기간 선택 안내 ────────────────────────────────────────────────────────


def _pick_period(page, start: str, end: str) -> str:
    # #10580 3: the period range folds under 기간으로 고르기; open it before typing dates.
    if not page.locator("#councilBookPeriodMore").evaluate("e => e.open"):
        page.locator("#councilBookPeriodMore summary").click()
    page.locator("#councilBookStart").fill(start)
    page.locator("#councilBookEnd").fill(end)
    page.locator("#councilBookSelectPeriod").click()
    page.wait_for_function(
        "() => { const s = document.querySelector('#councilBookPeriodStatus');"
        " return !!s && s.textContent.indexOf('확인하는 중') < 0 && s.textContent.indexOf('건을') >= 0; }",
        timeout=10000,
    )
    return page.locator("#councilBookPeriodStatus").inner_text()


def test_4_period_status_is_only_the_count_when_every_record_has_a_date(browser, url):
    ctx, page, _state = _open(browser, width=1280, meetings=MEETINGS[:1],
                              contents={"m1": CONTENTS["m1"]})
    try:
        _tool(page, url, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: records and draft sit in the 활동집 tab
        assert _pick_period(page, "2026-12-01", "2026-12-31") == "1건을 선택했습니다."
    finally:
        ctx.close()


def test_4_period_status_keeps_the_undated_clause_when_a_record_has_no_date(browser, url):
    undated = {"id": "m3", "name": "날짜 없는 메모.txt", "doc_kind": "meeting",
               "media_type": "text/plain", "country": "kr"}
    ctx, page, _state = _open(browser, width=1280, extra=[undated],
                              contents={**CONTENTS, "m3": "회의 일시는 적지 않은 메모."})
    try:
        _tool(page, url, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: records and draft sit in the 활동집 tab
        assert _pick_period(page, "2026-12-01", "2026-12-31") == (
            "2건을 선택했습니다. 날짜를 확인할 수 없는 1건은 직접 확인해 선택해 주세요."
        )
    finally:
        ctx.close()


# ── 5: 390 이하에서 '의견 보내기' 단추는 떠 있지 않고 화면 내용 맨 아래 ──────────────


OVERLAP_JS = r'''() => {
  const b = document.querySelector('.pf-cfb-open');
  if (!b) return {missing: true};
  const r = b.getBoundingClientRect();
  const hits = [];
  document.querySelectorAll('button, a[href], input, select, textarea, label, h1, h2, h3').forEach((e) => {
    if (e === b || b.contains(e) || e.contains(b)) return;
    if (e.closest('[hidden]')) return;
    const cs = getComputedStyle(e);
    if (cs.visibility === 'hidden' || cs.display === 'none') return;
    const q = e.getBoundingClientRect();
    if (q.width < 2 || q.height < 2) return;
    const ix = Math.min(r.right, q.right) - Math.max(r.left, q.left);
    const iy = Math.min(r.bottom, q.bottom) - Math.max(r.top, q.top);
    if (ix > 1 && iy > 1) hits.push(String(e.innerText || e.value || e.name || e.tagName).trim().slice(0, 16));
  });
  const cs = getComputedStyle(b);
  return {position: cs.position, width: r.width, height: r.height, top: r.top, left: r.left,
          innerWidth: window.innerWidth, innerHeight: window.innerHeight, hits: hits};
}'''


@pytest.mark.parametrize("width", [360, 390, 620])
def test_5_feedback_button_is_in_the_flow_at_the_end_of_the_content(browser, url, width):
    ctx, page, _state = _open(browser, width=width)
    try:
        _tool(page, url, "sns")
        page.locator(".pf-cfb-open").wait_for(state="attached")
        first = page.evaluate(OVERLAP_JS)
        assert first["position"] == "static", first
        assert first["width"] >= 44 and first["height"] >= 44, first
        total = page.evaluate("() => document.documentElement.scrollHeight - window.innerHeight")
        steps = list(range(0, max(total, 0) + 1, 90)) + [max(total, 0)]
        for y in steps:
            page.evaluate("(v) => window.scrollTo(0, v)", y)
            page.wait_for_timeout(30)
            m = page.evaluate(OVERLAP_JS)
            assert m["hits"] == [], (width, y, m)
        page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
        page.locator(".pf-cfb-open").click()
        panel = page.locator("form.pf-cfb-panel[role='dialog']")
        panel.wait_for(state="visible")
        box = panel.bounding_box()
        assert box["x"] >= -0.5 and box["x"] + box["width"] <= width + 0.5, (width, box)
        assert box["y"] >= -0.5 and box["y"] + box["height"] <= 844 + 0.5, (width, box)
    finally:
        ctx.close()


@pytest.mark.parametrize("width", [621, 1280])
def test_5_feedback_button_uses_the_content_edge_below_1200(browser, url, width):
    ctx, page, _state = _open(browser, width=width)
    try:
        _tool(page, url, "sns")
        page.locator(".pf-cfb-open").wait_for(state="attached")
        m = page.evaluate(OVERLAP_JS)
        assert m["position"] == ("static" if width < 1200 else "fixed"), (width, m)
    finally:
        ctx.close()


# ── 6: 390 활동 기록 체크 칸의 누르는 자리 44×44 이상, 옆 글자·단추와 겹치지 않음 ─────


ARCHIVE_JS = r'''() => {
  const ov = (a, b) => !(a.right <= b.left || a.left >= b.right || a.bottom <= b.top || a.top >= b.bottom);
  const rows = Array.from(document.querySelectorAll('.council-archive-check')).map((label) => {
    const r = label.getBoundingClientRect();
    const li = label.closest('li');
    const over = li ? Array.from(li.querySelectorAll('button')).filter((b) => {
      const q = b.getBoundingClientRect();
      return q.width > 0 && ov(r, q);
    }).map((b) => String(b.innerText || b.className).trim().slice(0, 12)) : [];
    return {w: r.width, h: r.height, over: over};
  });
  return {scrollWidth: document.documentElement.scrollWidth, rows: rows};
}'''


def test_6_record_checkbox_press_area_is_44px_at_390_without_overlap(browser, url):
    ctx, page, _state = _open(browser, width=390)
    try:
        _tool(page, url, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: records and draft sit in the 활동집 tab
        page.locator(".council-archive-check").first.wait_for(state="attached")
        m = page.evaluate(ARCHIVE_JS)
        assert m["scrollWidth"] <= 390, m
        assert len(m["rows"]) == len(MEETINGS), m
        for row in m["rows"]:
            assert row["w"] >= 44 and row["h"] >= 44, row
            assert row["over"] == [], row
    finally:
        ctx.close()


# ── 7: 다크 모양 입력칸 테두리 3:1 · 다른 네 모양은 그대로 ────────────────────────


CONTRAST_JS = r'''() => {
  const parse = (s) => {
    const t = String(s).trim();
    if (t.indexOf('rgb') === 0) {
      const body = t.slice(t.indexOf('(') + 1, t.lastIndexOf(')'));
      const p = body.split(/[ ,\/]+/).filter(Boolean).map(Number);
      return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
    }
    if (t.indexOf('color(srgb') === 0) {
      const body = t.slice(t.indexOf(' ') + 1, t.lastIndexOf(')'));
      const p = body.split(/[ \/]+/).filter(Boolean).map(Number);
      return [p[0] * 255, p[1] * 255, p[2] * 255, p.length > 3 ? p[3] : 1];
    }
    return null;
  };
  const over = (fg, bg) => [0, 1, 2].map((i) => fg[i] * fg[3] + bg[i] * (1 - fg[3])).concat([1]);
  const lum = (c) => {
    const f = (v) => { v = v / 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]);
  };
  const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const effBg = (node) => {
    const layers = [];
    let n = node;
    while (n) {
      const c = parse(getComputedStyle(n).backgroundColor);
      if (c && c[3] > 0) { layers.push(c); if (c[3] >= 1) break; }
      n = n.parentElement;
    }
    let base = [255, 255, 255, 1];
    for (let i = layers.length - 1; i >= 0; i--) base = over(layers[i], base);
    return base;
  };
  // #10344 7: 화면의 입력칸·선택칸·여러 줄 칸 전부(머리말의 등급 선택, 기간 날짜 칸 포함).
  const fields = Array.from(document.querySelectorAll('input, textarea, select'))
    .filter((e) => ['hidden', 'file', 'checkbox', 'radio', 'range', 'submit', 'button'].indexOf(e.type) < 0)
    .filter((e) => e.getClientRects().length > 0);
  return fields.map((e) => {
    const border = parse(getComputedStyle(e).borderTopColor);
    const fieldBg = effBg(e);
    const outside = effBg(e.parentElement);
    return {
      name: e.name || e.id,
      vsField: ratio(over(border, fieldBg), fieldBg),
      vsOutside: ratio(over(border, outside), outside),
    };
  });
}'''

PAIRS_JS = r'''() => Array.from(document.querySelectorAll('.council-form input, .council-form textarea, .council-form select'))
  .map((e) => { const cs = getComputedStyle(e); return [cs.borderTopColor, cs.backgroundColor]; })'''


def _style(page, label: str) -> None:
    page.locator("#councilThemeTrigger").click()
    page.wait_for_timeout(200)
    page.locator(".council-theme-panel button", has_text=label).first.click()
    page.wait_for_timeout(200)
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)


@pytest.mark.parametrize("tool", ["speech", "sns", "meeting"])
@pytest.mark.parametrize("width", [390, 1280])
def test_7_dark_field_borders_reach_3_to_1_against_field_and_outside(browser, url, width, tool):
    ctx, page, _state = _open(browser, width=width)
    try:
        _tool(page, url, tool)
        _style(page, "다크")
        assert page.evaluate("() => document.documentElement.getAttribute('data-style')") == "dark"
        fields = page.evaluate(CONTRAST_JS)
        assert len(fields) >= 5, (tool, fields)
        for f in fields:
            assert f["vsField"] >= 3, (width, tool, f)
            assert f["vsOutside"] >= 3, (width, tool, f)
    finally:
        ctx.close()


@pytest.mark.parametrize("label", list(BASELINE_FIELDS))
def test_7_the_other_four_styles_keep_their_field_colours(browser, url, label):
    ctx, page, _state = _open(browser, width=1280)
    try:
        _tool(page, url, "speech")
        _style(page, label)
        pairs = {tuple(p) for p in page.evaluate(PAIRS_JS)}
        assert pairs == {BASELINE_FIELDS[label]}, (label, pairs)
    finally:
        ctx.close()
