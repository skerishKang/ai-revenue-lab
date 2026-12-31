# -*- coding: utf-8 -*-
"""#10640 휴대폰 화면 다듬기 7가지 — 실측 시험.

390×844 와 360×800 에서 실제 위치를 잰다. 서버는 가짜이고 운영 사이트에는
로그인하지 않는다.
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
PORT = 9475
BASE = f"http://127.0.0.1:{PORT}/apps/council/"
FILES = "/api/projects/test-council/files"
HEIGHTS = {360: 800, 390: 844, 1280: 800}

INSTA_ANSWER = (
    "겨울 행사에 오신 주민 여러분 반갑습니다.\n\n"
    "행사는 1월 9일 오전 10시에 시작합니다.\n\n"
    "#겨울행사 #다온구 #에너지절약 #난방온도20도 #주민센터"
    " #겨울철통학로안전캠페인함께하기아주긴해시태그 #가을나들이"
)
FACE_ANSWER = "겨울 행사 본문입니다.\n\n#겨울행사 #다온구"
BLOG_ANSWER = ("겨울 행사 제목\n\n블로그 본문입니다.\n\n"
                "#겨울행사 #다온구 #에너지절약 #난방온도20도 #주민센터"
                " #겨울철통학로안전캠페인함께하기아주긴해시태그 #가을나들이")
MEETING_ANSWER = "1. 회의 요약\n강당 사용과 예산을 논의했습니다."
BOOK_ANSWER = "가을 의정 활동집\n\n1장. 강당 사용\n\n주민센터 강당 사용을 논의했습니다."
BOOK_FACT = BOOK_ANSWER + "\n\n고친 곳: 0"

S: dict = {}


def _record(kind, key, name, day, **extra):
    row = {"id": key, "name": name, "media_type": "text/plain", "doc_kind": kind,
           "country": "kr", "created_at": day + "T01:00:00Z", "updated_at": day + "T01:00:00Z"}
    row.update(extra)
    return row


def _seed():
    """세 회의, 활동집 하나, SNS 글 둘."""
    S.clear()
    S.update({
        "records": [
            _record("meeting", "m1", "주민 민원 회의.txt", "2026-12-05"),
            _record("meeting", "m2", "예산 심의 회의.txt", "2026-11-20"),
            _record("meeting", "m3", "안전 점검 회의.txt", "2026-11-02"),
            _record("book", "b1", "활동집 - 2026년 11월 활동집.txt", "2026-12-01"),
            _record("sns", "s1", "SNS_인스타그램_겨울 행사_2027-01-01.txt", "2027-01-01",
                    content_chars=294),
            _record("sns", "s2", "SNS_페이스북_겨울 행사_2027-01-01.txt", "2027-01-01",
                    content_chars=324),
        ],
        "contents": {
            "m1": "회의 일시: 2026-12-05T10:00\n\n1. 회의 요약\n민원을 논의했습니다.",
            "m2": "회의 일시: 2026-11-20T10:00\n\n1. 회의 요약\n예산을 논의했습니다.",
            "m3": "회의 일시: 2026-11-02T10:00\n\n1. 회의 요약\n안전을 점검했습니다.",
            "b1": "활동집 - 2026년 11월 활동집\n\n1장. 활동\n내용입니다.",
            "s1": INSTA_ANSWER,
            "s2": FACE_ANSWER,
        },
        "saves": [],
        "chat_delay": {},
        "fail_read": set(),
        "hide_ids": set(),
    })


def _kind_of(prompt):
    if "[초안]" in prompt:
        return "fact"
    if "다음은 사용자가 선택한 활동 기록 본문입니다" in prompt:
        return "book"
    if "다음 회의 내용을 정리해 주세요" in prompt:
        return "meeting"
    if "인스타그램 게시글" in prompt:
        return "instagram"
    if "페이스북 게시글" in prompt:
        return "facebook"
    if "블로그 게시글" in prompt:
        return "blog"
    return "other"


class _Handler(BaseHTTPRequestHandler):
    """가짜 서버 — 정적 파일과 /api 계약만 흉내 낸다(운영 사이트 아님)."""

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
            wait = (S.get("chat_delay") or {}).get(kind, 0)
            if wait:
                time.sleep(wait)
            answer = {"instagram": INSTA_ANSWER, "facebook": FACE_ANSWER, "blog": BLOG_ANSWER,
                      "meeting": MEETING_ANSWER, "book": BOOK_ANSWER,
                      "fact": BOOK_FACT}.get(kind, BLOG_ANSWER)
            body = ("data: " + json.dumps({"delta": answer}, ensure_ascii=False)
                    + chr(10) + chr(10) + "event: done" + chr(10)
                    + 'data: {"done":true}' + chr(10) + chr(10))
            return self._send(200, raw=body.encode("utf-8"), content_type="text/event-stream")
        if path == "/api/auth/status":
            return self._send(200, {"authenticated": True, "member_grade": "pro",
                                    "user": {"name": "시험"}})
        if path == "/api/account/model-selection":
            return self._send(200, {"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"})
        if path == "/api/projects":
            return self._send(200, {"projects": [{"id": "test-council", "name": "의원3종"}]})
        if path == FILES and method == "POST":
            saved = json.loads(raw.decode("utf-8") or "{}")
            S["saves"].append(saved)
            key = "new-%d" % len(S["saves"])
            row = _record(saved.get("doc_kind") or "meeting", key, saved["name"], "2027-01-01",
                          media_type=saved.get("media_type", "text/plain"))
            S["records"].append(row)
            S["contents"][key] = saved.get("text", "")
            return self._send(200, {"file": row})
        if path == FILES:
            hidden = S.get("hide_ids") or set()
            return self._send(200, {"files": [r for r in S["records"] if r["id"] not in hidden]})
        if path.startswith(FILES + "/"):
            key = path.rsplit("/", 1)[1]
            if key in (S.get("fail_read") or set()):
                return self._send(500, {"error": {"code": "read_failed"}})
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
    ctx.grant_permissions(["clipboard-read", "clipboard-write"],
                          origin=f"http://127.0.0.1:{PORT}")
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


def _tool(page, tool):
    page.locator(f'button.council-card-select[data-tool="{tool}"]').first.click()
    page.locator(f'html[data-active-tool="{tool}"] #councilBack').wait_for()


def _wait_checks(page, count):
    page.wait_for_function(
        "n => document.querySelectorAll('#councilMeetingArchive .council-book-check').length === n",
        arg=count)


def _book_tab(page):
    page.locator("#councilMeetingTabBook").click()
    page.wait_for_function(
        "() => document.querySelector('#councilMeetingTabBook').getAttribute('aria-selected') === 'true'")


def _notes_tab(page):
    page.locator("#councilMeetingTabNotes").click()
    page.wait_for_function(
        "() => document.querySelector('#councilMeetingTabNotes').getAttribute('aria-selected') === 'true'")


# ── 1. 첫 화면 단추가 글과 같은 선에서 시작하고 좌우 여백이 같다 ────────────────


@pytest.mark.parametrize("width", [390, 360])
def test_1_hero_cta_starts_on_the_copy_line_with_equal_side_margins(browser, width):
    with _open(browser, width) as (page, _state):
        box = page.evaluate("""() => {
            const cta = document.querySelector('#councilHeroCta').getBoundingClientRect();
            const title = document.querySelector('.council-hero-copy .council-title').getBoundingClientRect();
            return {ctaLeft: cta.left, ctaRight: cta.right, titleLeft: title.left,
                    vw: document.documentElement.clientWidth};
        }""")
        assert round(box["ctaLeft"]) == round(box["titleLeft"]), box
        assert round(box["ctaLeft"]) == round(box["vw"] - box["ctaRight"]), box


# ── 2. 회의정리 탭 줄과 그 아래 내용 사이가 떠 있다 ────────────────────────────


@pytest.mark.parametrize("width", [390, 360])
def test_2_tab_row_keeps_a_gap_above_the_next_block(browser, width):
    with _open(browser, width) as (page, _state):
        _tool(page, "meeting")
        _wait_checks(page, 3)
        notes = page.evaluate("""() => {
            const tabs = document.querySelector('#councilMeetingTabs').getBoundingClientRect();
            const legend = document.querySelector('#councilMeetingPanelNotes .council-fieldset legend')
              .getBoundingClientRect();
            return legend.top - tabs.bottom;
        }""")
        _book_tab(page)
        book = page.evaluate("""() => {
            const tabs = document.querySelector('#councilMeetingTabs').getBoundingClientRect();
            const next = document.querySelector('#councilMeetingArchive').getBoundingClientRect();
            return next.top - tabs.bottom;
        }""")
        assert notes >= 12, {"notes_gap": notes, "book_gap": book}
        assert abs(notes - book) <= 2, {"notes_gap": notes, "book_gap": book}


# ── 3. 해시태그의 # 과 낱말이 갈라지지 않는다 (미리보기만) ─────────────────────


@pytest.mark.parametrize("width", [390, 360])
def test_3_hashtag_keeps_its_word_and_the_copied_text_matches(browser, width):
    with _open(browser, width) as (page, _state):
        _tool(page, "sns")
        page.locator("#councilSnsForm [name=event]").fill("겨울 행사")
        page.locator("#councilSnsForm [name=content]").fill("겨울 행사 안내")
        page.locator('.council-sns-tab[data-platform="instagram"]').click()
        page.locator("#councilSnsGenerate").click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsOutput').value.indexOf('#겨울행사') >= 0")
        page.wait_for_function("() => !document.querySelector('#councilSnsPreview').hidden")
        state = page.evaluate("""() => {
            const tags = Array.from(document.querySelectorAll('#councilSnsPreview .council-preview-tag'));
            const broken = [];
            tags.forEach(t => {
                const node = t.firstChild;
                if (!node || node.textContent.length < 2) return;
                const a = document.createRange(); a.setStart(node, 0); a.setEnd(node, 1);
                const b = document.createRange(); b.setStart(node, 1); b.setEnd(node, 2);
                if (Math.abs(a.getBoundingClientRect().top - b.getBoundingClientRect().top) > 1) {
                    broken.push(t.textContent.trim());
                }
            });
            return {count: tags.length, broken: broken,
                    previewText: document.querySelector('#councilSnsPreview .council-preview-para')
                                    .textContent,
                    output: document.querySelector('#councilSnsOutput').value};
        }""")
        assert state["count"] > 3, state
        # '#' 과 바로 다음 글자가 같은 줄에 있다 — 갈라지면 broken 에 남는다.
        assert state["broken"] == [], state
        # 미리보기 글자는 원문 그대로다 — 보이지 않는 글자나 태그가 끼지 않는다.
        assert ("".join(state["previewText"].split())
                == "".join(state["output"].split())), state
        page.locator("#councilSnsCopy").click()
        copied = page.evaluate("navigator.clipboard.readText()")
        assert copied.replace("\r\n", "\n").strip() == state["output"].strip()


# ── 4. 좁은 화면에서 목록 둘째 줄이 가운뎃점으로 시작하지 않는다 ────────────────


def test_4_saved_rows_drop_the_leading_separator_only_on_narrow_screens(browser):
    with _open(browser, 390) as (page, _state):
        _tool(page, "sns")
        page.wait_for_function(
            "() => document.querySelectorAll('#councilSnsSaved .council-saved-meta').length > 0")
        page.evaluate("document.fonts.ready")
        narrow = page.evaluate("""() => Array.from(
            document.querySelectorAll('#councilSnsSaved .council-saved-meta'))
            .map(m => ({
              seps: Array.from(m.querySelectorAll('.council-saved-meta-sep'))
                       .map(s => s.getClientRects().length),
              first: m.firstElementChild.getClientRects().length,
            }))""")
        assert narrow, "saved SNS rows must be drawn"
        assert all(row["first"] == 0 for row in narrow), narrow
        assert all(row["seps"][0] == 0 and row["seps"][-1] == 1 for row in narrow), narrow
        page.set_viewport_size({"width": 1280, "height": HEIGHTS[1280]})
        page.wait_for_timeout(200)
        wide = page.evaluate("""() => Array.from(
            document.querySelectorAll('#councilSnsSaved .council-saved-meta'))
            .map(m => Array.from(m.querySelectorAll('.council-saved-meta-sep'))
                       .map(s => s.getClientRects().length))""")
        assert all(seps == [1, 1] for seps in wide), wide


# ── 5. '활동집 만들기' 로 오면 방금 저장한 회의를 고른다 ────────────────────────


def _meeting_tool(page):
    _tool(page, "meeting")
    _wait_checks(page, 3)


def _save_meeting(page, title="방금 저장한 회의"):
    page.locator("#councilMeetingForm [name=title]").fill(title)
    page.locator("#councilMeetingForm [name=content]").fill("강당 사용을 논의했습니다.")
    page.locator("#councilMeetingGenerate").click()
    page.wait_for_function(
        "() => document.querySelector('#councilMeetingOutput').value.indexOf('회의 요약') >= 0"
        " && !document.querySelector('#councilMeetingGenerate').disabled")
    page.locator("#councilMeetingSave").click()
    page.wait_for_function("() => document.querySelector('#councilMeetingBookGo') !== null")


def test_5_book_go_ticks_the_just_saved_meeting(browser):
    with _open(browser, 390) as (page, _state):
        _meeting_tool(page)
        _save_meeting(page)
        _wait_checks(page, 4)
        page.locator("#councilMeetingBookGo").click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingTabBook').getAttribute('aria-selected') === 'true'")
        done = page.evaluate("""() => ({
            chosen: Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check:checked'))
                     .map(c => c.value),
            count: document.querySelector('#councilBookSelectedCount').innerText.trim(),
        })""")
        assert done["chosen"] == ["new-1"], done
        assert done["count"] == "1건 선택됨", done


def test_5_book_go_keeps_what_was_already_ticked(browser):
    with _open(browser, 390) as (page, _state):
        _meeting_tool(page)
        _book_tab(page)
        page.locator("#councilMeetingArchive .council-book-check").first.check()
        _notes_tab(page)
        _save_meeting(page)
        _wait_checks(page, 4)
        page.locator("#councilMeetingBookGo").click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingTabBook').getAttribute('aria-selected') === 'true'")
        done = page.evaluate("""() => ({
            chosen: Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check:checked'))
                     .map(c => c.value),
            count: document.querySelector('#councilBookSelectedCount').innerText.trim(),
        })""")
        assert sorted(done["chosen"]) == ["m1", "new-1"], done
        assert done["count"] == "2건 선택됨", done


def test_5_opening_the_tab_itself_changes_nothing(browser):
    with _open(browser, 390) as (page, _state):
        _meeting_tool(page)
        _save_meeting(page)
        _wait_checks(page, 4)
        _book_tab(page)
        done = page.evaluate("""() => ({
            chosen: Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check:checked'))
                     .map(c => c.value),
            count: document.querySelector('#councilBookSelectedCount').innerText.trim(),
        })""")
        assert done["chosen"] == [], done
        assert done["count"] == "0건 선택됨", done


# ── 6. 기간 설명은 펼쳤을 때, 기간 결과 안내는 접어도 보인다 ─────────────────────


def test_6_period_help_lives_in_the_fold_and_the_result_stays_outside(browser):
    with _open(browser, 390) as (page, _state):
        _meeting_tool(page)
        _book_tab(page)
        closed = page.evaluate("""() => {
            const fold = document.querySelector('#councilBookPeriodMore');
            const help = fold.querySelector('.council-book-period-help');
            const status = document.querySelector('#councilBookPeriodStatus');
            return {hasHelp: !!help, helpShown: !!help && help.checkVisibility(),
                    statusText: (status.innerText || '').trim(),
                    foldContains: fold.contains(status)};
        }""")
        assert closed["hasHelp"], closed
        assert closed["helpShown"] is False, closed
        assert closed["statusText"] == "", closed
        assert closed["foldContains"] is False, closed
        page.locator("#councilBookPeriodMore summary").click()
        page.wait_for_timeout(150)
        opened = page.evaluate("""() => {
            const help = document.querySelector('#councilBookPeriodMore .council-book-period-help');
            return {shown: help.checkVisibility(), text: help.innerText.trim()};
        }""")
        assert opened["shown"] is True and "기간을 선택하면" in opened["text"], opened
        page.locator("#councilBookStart").fill("2026-11-01")
        page.locator("#councilBookEnd").fill("2026-11-30")
        page.locator("#councilBookSelectPeriod").click()
        page.wait_for_function(
            "() => { const s = document.querySelector('#councilBookPeriodStatus');"
            " return s.textContent.indexOf('건을') >= 0; }")
        page.locator("#councilBookPeriodMore summary").click()
        after = page.evaluate("""() => {
            const status = document.querySelector('#councilBookPeriodStatus');
            return {shown: status.checkVisibility(), text: status.innerText.trim()};
        }""")
        assert after["shown"] is True and "건을 선택했습니다" in after["text"], after


# ── 7. 기록 제목 누르기 — 고르기는 네모 칸으로만, 제목은 기록을 연다 ────────────


def _notes_state(page):
    return page.evaluate("""() => {
        const tabs = document.querySelector('#councilMeetingTabNotes');
        return {
          notesShown: document.querySelector('#councilMeetingPanelNotes').hidden === false,
          notesSelected: tabs.getAttribute('aria-selected'),
          bookShown: document.querySelector('#councilMeetingArchive').hidden === false,
          output: document.querySelector('#councilMeetingOutput').value,
          title: document.querySelector('#councilMeetingForm [name=title]').value,
          when: document.querySelector('#councilMeetingForm [name=when]').value,
          notice: document.querySelector('#councilMeetingNotice').innerText.trim(),
          chosen: Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check:checked'))
                   .map(c => c.value),
        };
    }""")


def _row_button(page, index=0):
    # li 의 바로 아래 단추가 기록 제목 단추다(↑↓ 는 span 안에 있다).
    return page.locator("#councilMeetingArchive .council-archive-item > button").nth(index)


@pytest.mark.parametrize("width", [390, 360])
def test_7_record_row_target_and_the_title_opens_it_in_the_notes_tab(browser, width):
    with _open(browser, width) as (page, _state):
        _meeting_tool(page)
        _book_tab(page)
        sizes = page.evaluate("""() => Array.from(
            document.querySelectorAll('#councilMeetingArchive .council-archive-item'))
            .map(li => {
              const label = li.querySelector('.council-archive-check').getBoundingClientRect();
              const box = li.querySelector('.council-book-check').getBoundingClientRect();
              const title = li.querySelector('button').getBoundingClientRect();
              return {label: Math.round(label.height), title: Math.round(title.height),
                      box: Math.round(box.height)};
            })""")
        assert all(s["label"] >= 44 for s in sizes), sizes
        assert all(s["title"] >= 44 for s in sizes), sizes
        _row_button(page).click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingPanelNotes').hidden === false")
        state = _notes_state(page)
        assert state["notesShown"] is True and state["notesSelected"] == "true", state
        assert state["bookShown"] is False, state
        assert state["title"] == "주민 민원 회의", state
        assert state["when"] == "2026-12-05T10:00", state
        assert "민원을 논의했습니다" in state["output"], state
        assert "를 열었습니다" in state["notice"], state
        # 제목을 눌러도 고르기는 바뀌지 않는다.
        assert state["chosen"] == [], state
        assert page.locator("#councilBookSelectedCount").inner_text().strip() == "0건 선택됨"
        # 결과 칸 높이가 본문에 맞는다.
        size = page.evaluate("""() => {
            const out = document.querySelector('#councilMeetingOutput');
            return {style: parseFloat(out.style.height), scroll: out.scrollHeight};
        }""")
        assert abs(size["style"] - max(96, size["scroll"])) <= 2, size
        # 활동집 탭으로 돌아오면 골라 둔 것과 순서가 그대로다.
        _book_tab(page)
        back = page.evaluate("""() => ({
            order: Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check'))
                     .map(c => c.value),
            chosen: Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check:checked'))
                      .map(c => c.value),
        })""")
        assert back["order"] == ["m1", "m2", "m3"], back
        assert back["chosen"] == [], back


def test_7_unsaved_summary_asks_then_cancel_keeps_and_open_replaces(browser):
    with _open(browser, 390) as (page, _state):
        _meeting_tool(page)
        page.locator("#councilMeetingForm [name=title]").fill("새 회의")
        page.locator("#councilMeetingForm [name=content]").fill("강당 사용을 논의했습니다.")
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingOutput').value.indexOf('회의 요약') >= 0"
            " && !document.querySelector('#councilMeetingGenerate').disabled")
        draft = page.locator("#councilMeetingOutput").input_value()
        _book_tab(page)
        _row_button(page).click()
        page.wait_for_selector("#councilArchiveOpenConfirm")
        assert "저장하지 않은 내용이 있습니다" in page.locator("#councilArchiveOpenConfirm").inner_text()
        page.locator("#councilArchiveOpenNo").click()
        cancelled = page.evaluate("""() => ({
            asked: document.querySelectorAll('#councilArchiveOpenConfirm').length,
            output: document.querySelector('#councilMeetingOutput').value,
            title: document.querySelector('#councilMeetingForm [name=title]').value,
            bookShown: document.querySelector('#councilMeetingArchive').hidden === false,
        })""")
        assert cancelled["asked"] == 0, cancelled
        assert cancelled["output"] == draft, cancelled
        assert cancelled["title"] == "새 회의", cancelled
        assert cancelled["bookShown"] is True, cancelled
        _row_button(page).click()
        page.locator("#councilArchiveOpenYes").click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingPanelNotes').hidden === false")
        after = _notes_state(page)
        assert "민원을 논의했습니다" in after["output"], after
        assert after["title"] == "주민 민원 회의", after


def test_7_only_typed_notes_ask_and_a_saved_summary_does_not(browser):
    with _open(browser, 390) as (page, _state):
        _meeting_tool(page)
        page.locator("#councilMeetingForm [name=content]").fill("회의 내용만 적어 둔 상태")
        _book_tab(page)
        _row_button(page).click()
        page.wait_for_selector("#councilArchiveOpenConfirm")
        page.locator("#councilArchiveOpenNo").click()
        _notes_tab(page)
        page.locator("#councilMeetingForm [name=title]").fill("방금 저장한 회의")
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingOutput').value.indexOf('회의 요약') >= 0"
            " && !document.querySelector('#councilMeetingGenerate').disabled")
        page.locator("#councilMeetingSave").click()
        page.wait_for_function("() => document.querySelector('#councilMeetingBookGo') !== null")
        _wait_checks(page, 4)
        _book_tab(page)
        _row_button(page).click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingPanelNotes').hidden === false")
        assert page.locator("#councilArchiveOpenConfirm").count() == 0
        state = _notes_state(page)
        assert state["title"] == "주민 민원 회의", state


def test_7_read_failure_stays_in_the_book_tab_and_says_so(browser):
    with _open(browser, 390) as (page, state):
        _meeting_tool(page)
        _book_tab(page)
        state["fail_read"] = {"m1"}
        _row_button(page).click()
        page.wait_for_function(
            "() => { const n = document.querySelector('#councilMeetingArchiveNotice');"
            " return !!n && !n.hidden && n.textContent.length > 0; }")
        now = _notes_state(page)
        assert now["bookShown"] is True and now["notesSelected"] == "false", now
        assert "읽을 수 없습니다" in page.locator("#councilMeetingArchiveNotice").inner_text()


def test_7_while_building_it_asks_to_wait_and_opens_nothing(browser):
    with _open(browser, 390) as (page, state):
        _meeting_tool(page)
        state["chat_delay"] = {"meeting": 1.2}
        page.locator("#councilMeetingForm [name=title]").fill("새 회의")
        page.locator("#councilMeetingForm [name=content]").fill("강당 사용을 논의했습니다.")
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_function("() => document.querySelector('#councilMeetingGenerate').disabled")
        _book_tab(page)
        _row_button(page).click()
        page.wait_for_function(
            "() => { const n = document.querySelector('#councilMeetingArchiveNotice');"
            " return !!n && !n.hidden && n.textContent.length > 0; }")
        said = page.locator("#councilMeetingArchiveNotice").inner_text()
        assert "요약을 만드는 중입니다. 끝난 뒤 열어 주세요." in said, said
        now = _notes_state(page)
        assert now["bookShown"] is True and now["notesSelected"] == "false", now
        assert "민원을 논의했습니다" not in now["output"], now


def test_7_two_records_quickly_open_only_the_last_one(browser):
    with _open(browser, 390) as (page, _state):
        _meeting_tool(page)
        _book_tab(page)
        # 두 번을 한 자바스크립트 차례에 누른다 — 첫 읽기가 끝나기 전에 둘째가 온다.
        page.evaluate("""() => {
            const rows = document.querySelectorAll(
              '#councilMeetingArchive .council-archive-item > button');
            rows[0].click();
            rows[2].click();
        }""")
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingPanelNotes').hidden === false")
        page.wait_for_timeout(800)
        state_now = _notes_state(page)
        assert state_now["title"] == "안전 점검 회의", state_now
        assert "안전을 점검했습니다" in state_now["output"], state_now


# ── 5 (이어서). pendingBookPick 이 남지 않는다 · 블로그 해시태그 ───────────────


def test_5_pending_book_pick_is_dropped_when_the_record_is_missing(browser):
    with _open(browser, 390) as (page, state):
        _meeting_tool(page)
        state["hide_ids"] = {"new-1"}
        _save_meeting(page, title="첫 저장")
        _wait_checks(page, 3)  # 저장한 기록이 목록에 없다
        page.locator("#councilMeetingBookGo").click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingTabBook').getAttribute('aria-selected') === 'true'")
        page.wait_for_timeout(400)
        assert page.locator("#councilMeetingArchive .council-book-check:checked").count() == 0
        # 기록이 다시 보이게 되어도, 나중에 저절로 골라지지 않는다.
        state["hide_ids"] = set()
        _notes_tab(page)
        page.locator("#councilMeetingForm [name=title]").fill("두 번째 저장")
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingOutput').value.indexOf('회의 요약') >= 0"
            " && !document.querySelector('#councilMeetingGenerate').disabled")
        page.locator("#councilMeetingSave").click()
        page.wait_for_function("() => document.querySelector('#councilMeetingBookGo') !== null")
        _wait_checks(page, 5)
        page.wait_for_timeout(300)
        assert page.locator("#councilMeetingArchive .council-book-check:checked").count() == 0


def test_3_blog_preview_keeps_hashtags_and_the_copied_text_matches(browser):
    with _open(browser, 390) as (page, _state):
        _tool(page, "sns")
        page.locator("#councilSnsForm [name=event]").fill("겨울 행사")
        page.locator("#councilSnsForm [name=content]").fill("겨울 행사 안내")
        page.locator("#councilSnsGenerate").click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsOutput').value.indexOf('#겨울행사') >= 0")
        page.wait_for_function("() => !document.querySelector('#councilSnsPreview').hidden")
        state = page.evaluate("""() => {
            const tags = Array.from(document.querySelectorAll('#councilSnsPreview .council-preview-tag'));
            const broken = [];
            tags.forEach(t => {
                const node = t.firstChild;
                if (!node || node.textContent.length < 2) return;
                const a = document.createRange(); a.setStart(node, 0); a.setEnd(node, 1);
                const b = document.createRange(); b.setStart(node, 1); b.setEnd(node, 2);
                if (Math.abs(a.getBoundingClientRect().top - b.getBoundingClientRect().top) > 1) {
                    broken.push(t.textContent.trim());
                }
            });
            const paras = Array.from(document.querySelectorAll('#councilSnsPreview .council-preview-para'));
            return {tags: tags.length, broken: broken, paras: paras.length,
                    previewText: paras.map(p => p.textContent).join(''),
                    output: document.querySelector('#councilSnsOutput').value};
        }""")
        assert state["tags"] > 3, state
        assert state["broken"] == [], state
        assert state["paras"] >= 2, state
        assert ("".join(state["previewText"].split())
                == "".join(state["output"].split())), state
        page.locator("#councilSnsCopy").click()
        copied = page.evaluate("navigator.clipboard.readText()")
        assert copied.replace("\r\n", "\n").strip() == state["output"].strip()
