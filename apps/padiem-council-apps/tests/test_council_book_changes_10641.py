# -*- coding: utf-8 -*-
"""#10641 활동집 '고친 곳 보기' — 문장 비교와 화면 시험.

가짜 서버만 쓴다(운영 사이트에 로그인하지 않는다). 브라우저는 헤드리스다.
"""
from __future__ import annotations

import json
import mimetypes
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
THEMES = STATIC.parents[1] / "padiem-chat" / "static"
PORT = 9476
BASE = f"http://127.0.0.1:{PORT}/apps/council/"
FILES = "/api/projects/test-council/files"
HEIGHTS = {360: 800, 390: 844, 1280: 800}

DRAFT = (
    "가을 의정 활동집\n\n"
    "1장. 강당 사용\n\n"
    "주민센터 강당 사용을 논의했습니다.\n"
    "예산은 다음 달에 정합니다.\n"
)
CHECKED_ONE = (
    "가을 의정 활동집\n\n"
    "1장. 강당 사용\n\n"
    "주민센터 강당 사용을 결정했습니다.\n"
    "예산은 다음 달에 정합니다.\n"
    "\n고친 곳: 1"
)
CHECKED_SAME = DRAFT + "\n고친 곳: 0"

S: dict = {}


def _record(kind, key, name, day):
    return {"id": key, "name": name, "media_type": "text/plain", "doc_kind": kind,
            "country": "kr", "created_at": day + "T01:00:00Z", "updated_at": day + "T01:00:00Z"}


def _seed():
    S.clear()
    S.update({
        "records": [
            _record("meeting", "m1", "주민 민원 회의.txt", "2026-12-05"),
            _record("meeting", "m2", "예산 심의 회의.txt", "2026-11-20"),
            _record("meeting", "m3", "안전 점검 회의.txt", "2026-11-02"),
        ],
        "contents": {
            "m1": "회의 일시: 2026-12-05T10:00\n\n1. 회의 요약\n민원을 논의했습니다.",
            "m2": "회의 일시: 2026-11-20T10:00\n\n1. 회의 요약\n예산을 논의했습니다.",
            "m3": "회의 일시: 2026-11-02T10:00\n\n1. 회의 요약\n안전을 점검했습니다.",
        },
        "saves": [],
        "draft": DRAFT,
        "checked": CHECKED_ONE,
        "fact_fail": False,
        "fact_calls": 0,
        "auth": True,
    })


def _kind_of(prompt):
    if "[초안]" in prompt:
        return "fact"
    if "다음은 사용자가 선택한 활동 기록 본문입니다" in prompt:
        return "book"
    if "다음 회의 내용을 정리해 주세요" in prompt:
        return "meeting"
    return "other"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def _send(self, status, payload=None, content_type="application/json", raw=None):
        body = raw if raw is not None else json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _static(self, path):
        if path in ("/apps/council", "/apps/council/"):
            target = STATIC / "index.html"
        elif path.startswith("/apps/council/static/"):
            target = (STATIC / path.partition("/static/")[2]).resolve()
            if not target.is_relative_to(STATIC):
                return self.send_error(404)
        elif path in ("/padiem-tokens.css", "/padiem-themes.css"):
            target = THEMES / path[1:]
        else:
            return self.send_error(404)
        if not target.is_file():
            return self.send_error(404)
        body = target.read_bytes()
        self._send(200, raw=body,
                   content_type=mimetypes.guess_type(str(target))[0] or "application/octet-stream")

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            return self._api("GET", path, b"")
        return self._static(path)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        return self._api("POST", urlsplit(self.path).path, raw)

    def _api(self, method, path, raw):
        if path == "/api/chat/stream":
            kind = _kind_of(raw.decode("utf-8", "replace"))
            if kind == "fact":
                S["fact_calls"] += 1
                if S.get("fact_fail"):
                    return self._send(500, {"error": {"code": "upstream_failed"}})
                answer = S["checked"]
            elif kind == "book":
                answer = S["draft"]
            else:
                answer = "1. 회의 요약\n강당 사용과 예산을 논의했습니다."
            body = ("data: " + json.dumps({"delta": answer}, ensure_ascii=False)
                    + chr(10) + chr(10) + "event: done" + chr(10)
                    + 'data: {"done":true}' + chr(10) + chr(10))
            return self._send(200, raw=body.encode("utf-8"), content_type="text/event-stream")
        if path == "/api/auth/status":
            if not S.get("auth", True):
                return self._send(200, {"authenticated": False})
            return self._send(200, {"authenticated": True, "member_grade": "pro",
                                    "user": {"name": "시험"}})
        if path == "/api/auth/logout":
            S["auth"] = False
            return self._send(200, {"ok": True})
        if path == "/api/account/model-selection":
            return self._send(200, {"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"})
        if path == "/api/projects":
            return self._send(200, {"projects": [{"id": "test-council", "name": "의원3종"}]})
        if path == FILES and method == "POST":
            saved = json.loads(raw.decode("utf-8") or "{}")
            S["saves"].append(saved)
            key = "new-%d" % len(S["saves"])
            row = _record(saved.get("doc_kind") or "meeting", key, saved["name"], "2027-01-01")
            S["records"].append(row)
            S["contents"][key] = saved.get("text", "")
            return self._send(200, {"file": row})
        if path == FILES:
            return self._send(200, {"files": list(S["records"])})
        if path.startswith(FILES + "/"):
            key = path.rsplit("/", 1)[1]
            row = next(r for r in S["records"] if r["id"] == key)
            return self._send(200, {"file": {**row, "content": S["contents"].get(key, "")}})
        return self._send(404, {})


@pytest.fixture(scope="module")
def browser():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            instance = pw.chromium.launch(headless=True)
            try:
                yield instance
            finally:
                instance.close()
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _open(browser, width=390, style="light"):
    _seed()
    ctx = browser.new_context(viewport={"width": width, "height": HEIGHTS[width]}, locale="ko-KR",
                              timezone_id="Asia/Seoul", reduced_motion="reduce")
    ctx.set_default_timeout(8000)
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=f"http://127.0.0.1:{PORT}")
    ctx.add_init_script(
        "localStorage.removeItem('padiem-council-tool');"
        + "localStorage.setItem('padiem-council-style', '%s');" % style)
    try:
        page = ctx.new_page()
        page.goto(BASE)
        page.locator("#councilAuthAction", has_text="내 계정").wait_for()
        page.evaluate("document.fonts.ready")
        yield page, S
    finally:
        ctx.close()


def _meeting(page):
    page.locator('button.council-card-select[data-tool="meeting"]').first.click()
    page.locator('html[data-active-tool="meeting"] #councilBack').wait_for()
    page.wait_for_function(
        "() => document.querySelectorAll('#councilMeetingArchive .council-book-check').length === 3")


def _book_tab(page):
    page.locator("#councilMeetingTabBook").click()
    page.wait_for_function(
        "() => document.querySelector('#councilMeetingTabBook').getAttribute('aria-selected') === 'true'")


def _notes_tab(page):
    page.locator("#councilMeetingTabNotes").click()
    page.wait_for_function(
        "() => document.querySelector('#councilMeetingTabNotes').getAttribute('aria-selected') === 'true'")


def _build_book(page, state=None):
    _book_tab(page)
    page.locator("#councilMeetingArchive .council-book-check").first.check()
    page.locator("#councilBookGenerate").click()
    page.wait_for_function(
        "() => { const b = document.querySelector('#councilBookGenerate');"
        " const r = document.querySelector('#councilBookFactResult');"
        " return !b.disabled && r && !r.hidden && r.textContent.length > 0; }",
        timeout=15000)


def _wait_fold(page):
    page.wait_for_function(
        "() => { const d = document.querySelector('#councilBookChangesMore');"
        " return d && !d.hidden && d.querySelectorAll('.council-book-change').length > 0; }",
        timeout=20000)


def _changed(page, before, after):
    """페이지 안의 비교 함수를 그대로 부른다(AI 호출 없음)."""
    return page.evaluate(
        "([a, b]) => window.PadiemCouncilApps.meeting.bookChanges(a, b)", [before, after])


def _rows(page):
    return page.evaluate("""() => Array.from(
        document.querySelectorAll('#councilBookChangesList .council-book-change')).map(li => ({
          kind: li.getAttribute('data-kind'),
          label: li.querySelector('.council-book-change-kind').textContent,
          tags: Array.from(li.querySelectorAll('.council-book-change-tag')).map(t => t.textContent),
          texts: Array.from(li.querySelectorAll('.council-book-change-text')).map(t => t.textContent),
        }))""")


# ── 1. 문장 나누기와 맞대기 (AI 를 부르지 않는다) ───────────────────────────────


@pytest.mark.parametrize("width", [390])
def test_1_one_changed_sentence_makes_one_pair(browser, width):
    with _open(browser, width) as (page, _state):
        _meeting(page)
        items = _changed(page, "강당 사용을 논의했습니다. 예산은 다음 달에 정합니다.",
                         "강당 사용을 결정했습니다. 예산은 다음 달에 정합니다.")
        assert len(items) == 1, items
        assert items[0]["kind"] == "changed", items
        assert items[0]["before"] == "강당 사용을 논의했습니다.", items
        assert items[0]["after"] == "강당 사용을 결정했습니다.", items


def test_1_many_changed_sentences_and_none(browser):
    with _open(browser, 390) as (page, _state):
        _meeting(page)
        many = _changed(
            page,
            "강당 사용을 논의했습니다. 예산은 다음 달에 정합니다. 안전 점검도 했습니다.",
            "강당 사용을 결정했습니다. 예산은 이번 달에 정합니다. 안전 점검도 마쳤습니다.")
        assert len(many) == 3, many
        assert all(item["kind"] == "changed" for item in many), many
        assert _changed(page, "같은 문장입니다. 둘째 문장입니다.", "같은 문장입니다. 둘째 문장입니다.") == []


def test_1_removed_and_added_sentences_are_named(browser):
    with _open(browser, 390) as (page, _state):
        _meeting(page)
        items = _changed(page, "민원을 논의했습니다. 덧붙인 문장입니다.", "민원을 논의했습니다.")
        assert [i["kind"] for i in items] == ["removed"], items
        assert items[0]["before"] == "덧붙인 문장입니다.", items
        added = _changed(page, "민원을 논의했습니다.", "민원을 논의했습니다. 새로 넣은 문장입니다.")
        assert [i["kind"] for i in added] == ["added"], added
        assert added[0]["after"] == "새로 넣은 문장입니다.", added


def test_1_a_sentence_that_only_moved_is_not_counted(browser):
    with _open(browser, 390) as (page, _state):
        _meeting(page)
        moved = _changed(
            page,
            "첫 문장입니다. 옮길 문장입니다. 마지막 문장입니다.",
            "옮길 문장입니다. 첫 문장입니다. 마지막 문장입니다.")
        assert moved == [], moved


def test_1_markers_and_line_breaks_only_are_not_changes(browser):
    with _open(browser, 390) as (page, _state):
        _meeting(page)
        same = _changed(
            page,
            "1. 강당 사용을 논의했습니다.\n2. 예산은 다음 달에 정합니다.",
            "  - 강당 사용을 논의했습니다.\n\n   • 예산은 다음 달에 정합니다.  ")
        assert same == [], same
        # 목록 기호만 다른데 문장이 그대로면 3곳이 아니라 0곳이다.
        none = _changed(
            page,
            "1장. 활동\n- 민원을 논의했습니다.",
            "1장. 활동\n민원을 논의했습니다.")
        assert none == [], none


def test_1_dates_and_decimals_are_not_split(browser):
    with _open(browser, 390) as (page, _state):
        _meeting(page)
        text = "평균 기온은 3.5도였습니다. 회의는 2027. 1. 5. 에 엽니다. 다음 문장입니다."
        items = _changed(page, text, text)
        assert items == [], items
        # 3.5도 가 한 문장으로 남아야 한다 — 문장을 잘라 보낸다.
        parts = page.evaluate(
            "() => window.PadiemCouncilApps.meeting.bookChanges('3.5도입니다.', 'x')")
        assert len(parts) == 1 and parts[0]["before"] == "3.5도입니다.", parts
        date = page.evaluate(
            "() => window.PadiemCouncilApps.meeting.bookChanges('2027. 1. 5. 일정입니다.', 'x')")
        assert len(date) == 1 and date[0]["before"] == "2027. 1. 5. 일정입니다.", date


# ── 2. 화면: 안내 숫자, 접기, 목록 ────────────────────────────────────────────


def test_2_one_change_shows_the_fold_closed_with_a_44px_summary(browser):
    with _open(browser, 390) as (page, _state):
        _meeting(page)
        _build_book(page)
        said = page.locator("#councilBookFactResult").inner_text().strip()
        assert said == "원문과 대조해 1곳을 고쳤습니다", said
        fold = page.evaluate("""() => {
            const d = document.querySelector('#councilBookChangesMore');
            const s = d.querySelector('summary');
            return {open: d.open, hidden: d.hidden, label: s.textContent.trim(),
                    height: Math.round(s.getBoundingClientRect().height),
                    rows: d.querySelectorAll('.council-book-change').length};
        }""")
        assert fold["open"] is False and fold["hidden"] is False, fold
        assert fold["label"] == "고친 곳 보기", fold
        assert fold["height"] >= 44, fold
        assert fold["rows"] == 1, fold
        page.locator("#councilBookChangesMore > summary").click()
        page.wait_for_function("() => document.querySelector('#councilBookChangesMore').open")
        rows = _rows(page)
        assert len(rows) == 1, rows
        assert rows[0]["kind"] == "changed", rows
        assert rows[0]["label"] == "바뀐 문장", rows
        assert rows[0]["tags"] == ["고치기 전", "고친 뒤"], rows
        assert rows[0]["texts"][0] == "주민센터 강당 사용을 논의했습니다.", rows
        assert rows[0]["texts"][1] == "주민센터 강당 사용을 결정했습니다.", rows


def test_2_the_number_is_the_real_count_not_the_ai_count(browser):
    with _open(browser, 390) as (page, state):
        state["checked"] = CHECKED_ONE.replace("고친 곳: 1", "고친 곳: 5")
        _meeting(page)
        _build_book(page)
        said = page.locator("#councilBookFactResult").inner_text().strip()
        assert said == "원문과 대조해 1곳을 고쳤습니다", said
        assert page.locator("#councilBookChangesList .council-book-change").count() == 1


def test_2_zero_places_says_so_and_has_no_fold(browser):
    with _open(browser, 390) as (page, state):
        state["checked"] = CHECKED_SAME.replace("고친 곳: 0", "고친 곳: 3")
        _meeting(page)
        _build_book(page)
        said = page.locator("#councilBookFactResult").inner_text().strip()
        assert said == "원문과 대조했습니다", said
        assert page.locator("#councilBookChangesMore").is_hidden()
        assert page.locator("#councilBookChangesList .council-book-change").count() == 0


def test_2_a_failed_check_keeps_the_old_notice_and_adds_no_fold(browser):
    with _open(browser, 390) as (page, state):
        state["fact_fail"] = True
        _meeting(page)
        _book_tab(page)
        page.locator("#councilMeetingArchive .council-book-check").first.check()
        page.locator("#councilBookGenerate").click()
        page.wait_for_function(
            "() => { const r = document.querySelector('#councilBookFactResult');"
            " return r && !r.hidden && r.textContent.length > 0; }", timeout=15000)
        said = page.locator("#councilBookFactResult").inner_text().strip()
        assert said == "원문 대조를 하지 못했습니다. 사실관계를 직접 확인해 주세요", said
        assert page.locator("#councilBookChangesMore").is_hidden()
        # 첫 초안은 그대로 남는다.
        assert "논의했습니다" in page.locator("#councilBookOutput").input_value()


def test_2_removed_and_added_rows_carry_their_words(browser):
    with _open(browser, 390) as (page, state):
        state["draft"] = "가을 의정 활동집\n\n민원을 논의했습니다.\n덧붙인 문장입니다.\n"
        state["checked"] = "가을 의정 활동집\n\n민원을 논의했습니다.\n새로 넣은 문장입니다.\n\n고친 곳: 1"
        _meeting(page)
        _build_book(page)
        page.locator("#councilBookChangesMore > summary").click()
        page.wait_for_function("() => document.querySelector('#councilBookChangesMore').open")
        rows = _rows(page)
        assert len(rows) == 1, rows
        assert rows[0]["kind"] == "changed", rows
        state["checked"] = "가을 의정 활동집\n\n민원을 논의했습니다.\n\n고친 곳: 1"
        page.locator("#councilBookGenerate").click()
        page.wait_for_function(
            "() => document.querySelector('#councilBookFactResult').textContent.indexOf('원문과') >= 0"
            " && !document.querySelector('#councilBookGenerate').disabled", timeout=15000)
        page.locator("#councilBookChangesMore > summary").click()
        rows = _rows(page)
        assert [r["label"] for r in rows] == ["뺀 문장"], rows
        assert rows[0]["tags"] == ["고치기 전"], rows


def test_2_tag_like_text_stays_text(browser):
    with _open(browser, 390) as (page, state):
        state["draft"] = "가을 의정 활동집\n\n민원을 논의했습니다.\n"
        state["checked"] = ("가을 의정 활동집\n\n민원을 논의했습니다.\n"
                            "<img src=x onerror=alert(1)> 태그처럼 생긴 글\n\n고친 곳: 1")
        _meeting(page)
        _build_book(page)
        page.locator("#councilBookChangesMore > summary").click()
        page.wait_for_function("() => document.querySelector('#councilBookChangesMore').open")
        found = page.evaluate("""() => {
            const list = document.querySelector('#councilBookChangesList');
            return {imgs: list.querySelectorAll('img').length,
                    scripts: list.querySelectorAll('script').length,
                    text: list.textContent};
        }""")
        assert found["imgs"] == 0 and found["scripts"] == 0, found
        assert "<img src=x onerror=alert(1)>" in found["text"], found


def test_2_the_list_never_reaches_the_body_copy_or_the_saved_file(browser):
    with _open(browser, 390) as (page, state):
        _meeting(page)
        _build_book(page)
        page.locator("#councilBookChangesMore > summary").click()
        page.wait_for_function("() => document.querySelector('#councilBookChangesMore').open")
        body = page.locator("#councilBookOutput").input_value()
        for word in ("고치기 전", "고친 뒤", "뺀 문장", "더한 문장", "바뀐 문장"):
            assert word not in body, body
        page.locator("#councilBookCopy").click()
        page.wait_for_timeout(200)
        copied = page.evaluate("() => navigator.clipboard.readText()")
        for word in ("고치기 전", "고친 뒤", "뺀 문장", "더한 문장"):
            assert word not in copied, copied
        page.locator("#councilBookSave").click()
        page.wait_for_selector(".council-book-open", timeout=15000)
        assert len(state["saves"]) == 1
        saved = state["saves"][0]["text"]
        for word in ("고치기 전", "고친 뒤", "뺀 문장", "더한 문장"):
            assert word not in saved, saved


def test_2_the_fold_goes_away_on_reopen_new_draft_and_logout(browser):
    with _open(browser, 390) as (page, _state):
        _meeting(page)
        _build_book(page)
        page.locator("#councilBookSave").click()
        page.wait_for_selector(".council-book-open", timeout=20000)
        assert page.locator("#councilBookChangesMore").is_hidden() is False
        # 저장된 활동집을 다시 열면 목록이 사라진다.
        page.locator(".council-book-open").first.click()
        page.wait_for_function("() => document.querySelector('#councilBookChangesMore').hidden",
                               timeout=15000)
        assert page.locator("#councilBookChangesList .council-book-change").count() == 0
        # 새로 만들기를 시작하면 앞의 목록이 먼저 사라지고, 끝나면 새 목록이 다시 선다.
        _book_tab(page)
        page.locator("#councilBookGenerate").click()
        page.wait_for_function(
            "() => document.querySelector('#councilBookChangesList').children.length === 0",
            timeout=15000)
        _wait_fold(page)
        # 로그아웃(새 화면) 뒤에도 없다.
        page.evaluate("() => document.querySelector('#councilAuthAction').click()")
        page.locator("#councilAccountLogout").click()
        page.wait_for_function("() => document.querySelector('#councilAuthAction').textContent.indexOf('로그인') >= 0",
                               timeout=15000)
        page.wait_for_timeout(300)
        assert page.locator("#councilBookChangesList .council-book-change").count() == 0


def test_2_many_places_still_fit_inside_the_fold(browser):
    with _open(browser, 390) as (page, state):
        before = [f"{i}번째 문장은 논의했습니다." for i in range(1, 41)]
        after = [f"{i}번째 문장은 결정했습니다." for i in range(1, 41)]
        state["draft"] = "가을 의정 활동집\n\n" + "\n".join(before) + "\n"
        state["checked"] = "가을 의정 활동집\n\n" + "\n".join(after) + "\n\n고친 곳: 40"
        _meeting(page)
        started = time.time()
        _build_book(page)
        assert time.time() - started < 20
        said = page.locator("#councilBookFactResult").inner_text().strip()
        assert said == "원문과 대조해 40곳을 고쳤습니다", said
        assert page.locator("#councilBookChangesMore").is_hidden() is False
        page.locator("#councilBookChangesMore > summary").click()
        inner = page.evaluate("""() => {
            const list = document.querySelector('#councilBookChangesList');
            const box = document.querySelector('#councilBookChangesMore');
            return {rows: list.children.length, inside: box.contains(list),
                    height: Math.round(box.getBoundingClientRect().height)};
        }""")
        assert inner["rows"] == 40 and inner["inside"] is True, inner
        over = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert over <= 1, over


# ── 3. #10640 에서 남은 작은 것 ─────────────────────────────────────────────


@pytest.mark.parametrize("width", [390, 360])
def test_3_the_open_question_never_splits_a_word(browser, width):
    with _open(browser, width) as (page, _state):
        _meeting(page)
        page.locator("#councilMeetingForm [name=content]").fill("회의 내용만 적어 둔 상태")
        _book_tab(page)
        page.locator("#councilMeetingArchive .council-archive-item > button").first.click()
        page.wait_for_selector("#councilArchiveOpenConfirm")
        split = page.evaluate("""() => {
            const p = document.querySelector('.council-archive-open-text');
            const node = p.firstChild;
            const at = node.textContent.indexOf('열까요');
            const range = document.createRange();
            range.setStart(node, at);
            range.setEnd(node, at + 3);
            return {lines: range.getClientRects().length,
                    style: getComputedStyle(p).wordBreak,
                    over: document.documentElement.scrollWidth - document.documentElement.clientWidth};
        }""")
        assert split["lines"] == 1, split
        assert split["over"] <= 1, split


def test_3_the_question_lives_in_a_valid_list_child_and_arrows_move_records(browser):
    with _open(browser, 390) as (page, _state):
        _meeting(page)
        page.locator("#councilMeetingForm [name=content]").fill("회의 내용만 적어 둔 상태")
        _book_tab(page)
        rows = page.locator("#councilMeetingArchive .council-archive-item > button")
        rows.nth(0).click()
        page.wait_for_selector("#councilArchiveOpenConfirm")
        shape = page.evaluate("""() => {
            const box = document.querySelector('#councilArchiveOpenConfirm');
            const ul = box.parentElement;
            return {tag: box.tagName, parent: ul.tagName,
                    strayDiv: Array.from(ul.children).filter(c => c.tagName === 'DIV').length};
        }""")
        assert shape["tag"] == "LI" and shape["parent"] == "UL", shape
        assert shape["strayDiv"] == 0, shape
        # 상자가 떠 있을 때 ↓ — 상자를 닫고 바로 옆 기록과 자리를 바꾼다.
        page.locator("#councilMeetingArchive .council-archive-item").first.locator(
            ".council-record-move").nth(1).click()
        page.wait_for_timeout(150)
        moved = page.evaluate("""() => ({
            order: Array.from(document.querySelectorAll(
                '#councilMeetingArchive .council-book-check')).map(c => c.value),
            asked: document.querySelectorAll('#councilArchiveOpenConfirm').length,
            strayDiv: Array.from(document.querySelector('#councilMeetingArchive ul').children)
                      .filter(c => c.tagName === 'DIV').length,
        })""")
        assert moved["asked"] == 0, moved
        assert moved["order"] == ["m2", "m1", "m3"], moved
        assert moved["strayDiv"] == 0, moved
        # 위로도 같다.
        page.locator("#councilMeetingArchive .council-archive-item").nth(1).locator(
            ".council-record-move").nth(0).click()
        page.wait_for_timeout(150)
        back = page.evaluate("""() => Array.from(document.querySelectorAll(
            '#councilMeetingArchive .council-book-check')).map(c => c.value)""")
        assert back == ["m1", "m2", "m3"], back


@pytest.mark.parametrize("width", [390, 360])
def test_3_nothing_overflows_horizontally_with_the_fold_open(browser, width):
    with _open(browser, width) as (page, _state):
        _meeting(page)
        _book_tab(page)
        page.locator("#councilMeetingArchive .council-book-check").first.check()
        page.locator("#councilBookGenerate").click()
        page.wait_for_function(
            "() => { const r = document.querySelector('#councilBookFactResult');"
            " return r && !r.hidden && r.textContent.length > 0; }", timeout=15000)
        page.locator("#councilBookChangesMore > summary").click()
        page.wait_for_function("() => document.querySelector('#councilBookChangesMore').open")
        over = page.evaluate("""() => {
            const d = document.documentElement;
            const wide = Array.from(document.querySelectorAll('#councilBookChangesMore *'))
              .filter(el => el.getBoundingClientRect().right > d.clientWidth + 1).length;
            return {page: d.scrollWidth - d.clientWidth, wide};
        }""")
        assert over["page"] <= 1 and over["wide"] == 0, over
