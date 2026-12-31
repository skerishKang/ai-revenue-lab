# -*- coding: utf-8 -*-
"""#10640 휴대폰 화면 다듬기 7가지 — 실측 시험.

390×844 와 360×800 에서 실제 위치를 잰다. 서버는 가짜이고 운영 사이트에는
로그인하지 않는다.
"""
from __future__ import annotations

import json
import mimetypes
import threading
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
BLOG_ANSWER = "겨울 행사 제목\n\n블로그 본문입니다."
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


class _Static(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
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
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def browser():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), _Static)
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


def _mock(route):
    req = route.request
    url = urlsplit(req.url)
    if url.netloc != f"127.0.0.1:{PORT}":
        return route.abort()
    path = url.path
    if not path.startswith("/api/"):
        return route.continue_()
    if path == "/api/chat/stream":
        raw = req.post_data or ""
        kind = _kind_of(raw)
        answer = {"instagram": INSTA_ANSWER, "facebook": FACE_ANSWER, "blog": BLOG_ANSWER,
                  "meeting": MEETING_ANSWER, "book": BOOK_ANSWER, "fact": BOOK_FACT}.get(kind, BLOG_ANSWER)
        body = ("data: " + json.dumps({"delta": answer}, ensure_ascii=False)
                + '\n\nevent: done\ndata: {"done":true}\n\n')
        return route.fulfill(content_type="text/event-stream", body=body)
    if path == "/api/auth/status":
        return route.fulfill(json={"authenticated": True, "member_grade": "pro",
                                   "user": {"name": "시험"}})
    if path == "/api/account/model-selection":
        return route.fulfill(json={"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"})
    if path == "/api/projects":
        return route.fulfill(json={"projects": [{"id": "test-council", "name": "의원3종"}]})
    if path == FILES and req.method == "POST":
        saved = req.post_data_json
        S["saves"].append(saved)
        key = "new-%d" % len(S["saves"])
        row = _record(saved.get("doc_kind") or "meeting", key, saved["name"], "2027-01-01",
                      media_type=saved.get("media_type", "text/plain"))
        S["records"].append(row)
        S["contents"][key] = saved.get("text", "")
        return route.fulfill(json={"file": row})
    if path == FILES:
        return route.fulfill(json={"files": S["records"]})
    if path.startswith(FILES + "/"):
        key = path.rsplit("/", 1)[1]
        row = next(r for r in S["records"] if r["id"] == key)
        return route.fulfill(json={"file": {**row, "content": S["contents"].get(key, "")}})
    return route.fulfill(json={})


@contextmanager
def _open(browser, width=390, style="light"):
    _seed()
    ctx = browser.new_context(viewport={"width": width, "height": HEIGHTS[width]}, locale="ko-KR",
                              timezone_id="Asia/Seoul", reduced_motion="reduce")
    ctx.set_default_timeout(8000)
    ctx.grant_permissions(["clipboard-read", "clipboard-write"],
                          origin=f"http://127.0.0.1:{PORT}")
    ctx.route("**/*", _mock)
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
        assert state["previewText"] == state["output"], state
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


# ── 7. 기록을 고르는 자리의 누를 수 있는 높이와, 제목으로도 골라진다 ─────────────


@pytest.mark.parametrize("width", [390, 360])
def test_7_record_row_has_a_44px_target_and_the_title_also_selects(browser, width):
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
        page.locator("#councilMeetingArchive .council-archive-item button").first.click()
        page.wait_for_timeout(300)
        state = page.evaluate("""() => ({
            chosen: Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check:checked'))
                     .map(c => c.value),
            count: document.querySelector('#councilBookSelectedCount').innerText.trim(),
        })""")
        assert state["chosen"] == ["m1"], state
        assert state["count"] == "1건 선택됨", state
