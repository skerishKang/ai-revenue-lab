# -*- coding: utf-8 -*-
"""#10580: 회의정리 화면을 '회의 정리'와 '활동집' 두 탭으로 나눈다.

The fake server follows the shipped project-file rules: PUT on a non text/plain
file answers 422, and a doc_kind name clash answers 409.
"""
from __future__ import annotations

import json
import mimetypes
import re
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
HOST = f"http://127.0.0.1:{PORT}"
BASE = f"{HOST}/apps/council/"
PROJECT = "test-council"
FILES = f"/api/projects/{PROJECT}/files"
HEIGHTS = {360: 780, 390: 844, 820: 1180, 1280: 900}
STYLES = ("light", "classic", "modern", "dark", "minimal")
TOUCH_MIN = 44
CONTRAST_MIN = 4.5
EDGE_TOLERANCE = 1.5
PHONE_TOP = 844  # 390×844: the first screen the 활동집 tab must fit into
TAB_NOTE = "회의 정리"
TAB_BOOK = "활동집"
SUMMARY = "### 1. 회의 요약\n강당 사용과 예산을 논의했습니다.\n\n## 2. 주요 논의사항\n- 강당 사용\n- 예산"
LONG_SUMMARY = "1. 회의 요약\n" + "\n\n".join(
    "%d. 안건 %d: 강당 사용과 예산을 논의했습니다. %s" % (n, n, "논의 내용을 자세히 적었습니다. " * 4)
    for n in range(1, 9))
BOOK_DRAFT = ("가을 의정 활동집\n\n1장. 강당 사용\n\n주민센터 강당 사용을 논의했습니다.\n\n"
              "2장. 예산\n\n예산 증액을 검토했습니다.\n\n[확인할 곳]\n1장: 주민 민원 회의 — 강당 사용 시간 확인")
BOOK_FACT = BOOK_DRAFT + "\n\n고친 곳: 1"
SNS_ANSWER = {"blog": "블로그 제목\n\n블로그 본문입니다.", "facebook": "페이스북 본문입니다.",
              "instagram": "인스타그램 본문입니다."}

S: dict = {}
def _reset(files=None, **extra):
    S.clear()
    S.update({
        "files": {}, "trash": {}, "seq": 0, "puts": [], "chat": [], "chat_max": 0,
        "chat_inflight": 0, "chat_delay": {}, "fail_chat": {}, "meeting_answer": SUMMARY,
        "book_answer": BOOK_DRAFT, "fact_answer": BOOK_FACT, "fail_post_names": set(),
    })
    S.update(extra)
    for f in (files or []):
        S["files"][f["id"]] = dict(f)
def _meta(f):
    return {k: v for k, v in f.items() if k not in ("content", "bytes", "stamp")}
def _add(name, media_type="text/plain", doc_kind="", content="", **dates):
    S["seq"] += 1
    fid = dates.pop("id", None) or ("f" + str(S["seq"]))
    day = dates.get("updated_at", "2026-12-27T05:00:00Z")
    f = {"id": fid, "name": name, "media_type": media_type, "doc_kind": doc_kind, "content": content,
         "created_at": dates.get("created_at", day), "updated_at": day}
    S["files"][fid] = f
    return f
def _record(fid, title, day, kind="meeting"):
    if kind == "book":
        return {"id": fid, "name": "활동집 - " + title + ".txt", "media_type": "text/plain", "doc_kind": "book",
                "content": "활동집 - " + title + "\n\n1장. 활동\n\n의정 활동 내용입니다.",
                "created_at": day + "T01:00:00Z", "updated_at": day + "T01:00:00Z"}
    return {"id": fid, "name": title + ".txt", "media_type": "text/plain", "doc_kind": "meeting",
            "content": "회의 일시: " + day + "T10:00\n\n1. 회의 요약\n" + title + " 논의했습니다.",
            "created_at": day + "T01:00:00Z", "updated_at": day + "T01:00:00Z"}
def _shelf():
    """Five meeting records and two stored activity books."""
    return [
        _record("m1", "주민 민원 회의", "2026-12-05"),
        _record("m2", "예산 심의 회의", "2026-11-20"),
        _record("m3", "안전 점검 회의", "2026-11-02"),
        _record("m4", "복지 위원회", "2026-10-15"),
        _record("m5", "정책 간담회", "2026-09-30"),
        _record("b1", "가을 활동집", "2026-12-01", kind="book"),
        _record("b2", "여름 활동집", "2026-08-10", kind="book"),
    ]
def _kind_of(prompt):
    if "[초안]" in prompt:
        return "fact"
    if "다음은 사용자가 선택한 활동 기록 본문입니다" in prompt:
        return "book"
    if "다음 회의 내용을 정리해 주세요" in prompt:
        return "meeting"
    for key, mark in (("blog", "블로그 게시글"), ("facebook", "페이스북 게시글"), ("instagram", "인스타그램 게시글")):
        if mark in prompt:
            return "sns-" + key
    return "other"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status, payload=None, content_type="application/json", raw=None):
        body = raw if raw is not None else json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self): self._api("GET")
    def do_POST(self): self._api("POST")
    def do_PUT(self): self._api("PUT")
    def do_DELETE(self): self._api("DELETE")

    def _api(self, method):
        url = urlsplit(self.path)
        path = url.path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not path.startswith("/api/"):
            if method == "GET":
                return self._static(path)
            return self._send(404)
        if path == "/api/auth/status":
            return self._send(200, {"authenticated": True, "member_grade": "pro", "user": {"id": "t1", "name": "시험"}})
        if path == "/api/account/model-selection":
            return self._send(200, {"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"})
        if path == "/api/projects":
            return self._send(200, {"projects": [{"id": PROJECT, "name": "의원3종"}]})
        if path == "/api/pc/pairings":
            return self._send(200, {"links": []})
        if path == "/api/chat/stream":
            return self._chat(raw)
        if path == FILES:
            return self._files_collection(method, raw)
        if path.startswith(FILES + "/"):
            return self._file_item(method, path[len(FILES) + 1:], raw)
        return self._send(404, {})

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
        data = target.read_bytes()
        self._send(200, raw=data, content_type=mimetypes.guess_type(str(target))[0] or "application/octet-stream")

    def _chat(self, raw):
        try:
            body = json.loads(raw.decode("utf-8"))
            prompt = body["messages"][0]["content"]
        except Exception:
            prompt = ""
        kind = _kind_of(prompt)
        S["chat_inflight"] += 1
        S["chat_max"] = max(S["chat_max"], S["chat_inflight"])
        S["chat"].append({"kind": kind, "prompt": prompt})
        try:
            wait = S["chat_delay"].get(kind, 0)
            if wait:
                time.sleep(wait)
            if S["fail_chat"].get(kind, 0) > 0:
                S["fail_chat"][kind] -= 1
                return self._send(500, {"error": {"code": "upstream_failed"}})
            if kind == "meeting":
                text = S["meeting_answer"]
            elif kind == "book":
                text = S["book_answer"]
            elif kind == "fact":
                text = S["fact_answer"]
            elif kind.startswith("sns-"):
                text = SNS_ANSWER[kind[4:]]
            else:
                text = SUMMARY
        finally:
            S["chat_inflight"] -= 1
        body_text = ("data: " + json.dumps({"delta": text}, ensure_ascii=False)
                     + '\n\nevent: done\ndata: {"done":true}\n\n')
        self._send(200, raw=body_text.encode("utf-8"), content_type="text/event-stream")

    def _files_collection(self, method, raw):
        if method == "GET":
            return self._send(200, {"files": [_meta(f) for f in S["files"].values()]})
        if method != "POST":
            return self._send(405)
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}
        name = body.get("name", "")
        doc_kind = body.get("doc_kind", "") or ""
        if name in S["fail_post_names"]:
            return self._send(503, {"error": {"code": "store_unavailable"}})
        if doc_kind:
            same = next((f for f in S["files"].values()
                         if f["name"] == name and f["doc_kind"] == doc_kind), None)
            if same:
                return self._send(409, {"error": {"code": "name_taken",
                                                  "existing": {"id": same["id"], "name": same["name"]}}})
        f = _add(name, media_type=body.get("media_type", "text/plain"), doc_kind=doc_kind,
                 content=body.get("text", ""))
        return self._send(200, {"file": _meta(f)})

    def _file_item(self, method, rest, raw):
        parts = rest.split("/")
        fid = parts[0]
        tail = "/".join(parts[1:])
        f = S["files"].get(fid)
        if not f:
            return self._send(404, {})
        if method == "DELETE":
            S["trash"][fid] = S["files"].pop(fid)
            return self._send(204, raw=b"")
        if method == "GET":
            return self._send(200, {"file": {**_meta(f), "content": f["content"]}})
        if method == "PUT":
            if f["media_type"] != "text/plain":
                S["puts"].append([fid, 422])
                return self._send(422, {"error": {"code": "invalid_document",
                                                  "message": "글 문서만 덮어쓸 수 있습니다."}})
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                body = {}
            f["content"] = body.get("text", "")
            S["puts"].append([fid, 200])
            return self._send(200, {"file": _meta(f), "previous": None})
        return self._send(405)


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
def _open(browser, width=390, style="light", files=None, **extra):
    _reset(files, **extra)
    ctx = browser.new_context(viewport={"width": width, "height": HEIGHTS[width]}, locale="ko-KR",
                              timezone_id="Asia/Seoul", reduced_motion="reduce")
    ctx.set_default_timeout(8000)
    ctx.add_init_script(
        "localStorage.removeItem('padiem-council-tool');"
        + "localStorage.setItem('padiem-council-style', '%s');" % style
    )
    try:
        page = ctx.new_page()
        page.goto(BASE)
        page.locator("#councilAuthAction", has_text="내 계정").wait_for()
        yield page, S
    finally:
        ctx.close()
def _tool(page, tool):
    page.locator(f'button.council-card-select[data-tool="{tool}"]').first.click()
    page.locator(f'html[data-active-tool="{tool}"] #councilBack').wait_for()
    if tool == "meeting":
        page.locator("#councilMeetingTabs").wait_for(state="visible")
def _wait_records(page, count):
    page.wait_for_function("n => document.querySelectorAll('#councilMeetingArchive .council-book-check').length === n", arg=count)
def _book_tab(page):
    page.locator("#councilMeetingTabBook").click()
    page.wait_for_function("() => document.querySelector('#councilMeetingTabBook').getAttribute('aria-selected') === 'true' && !document.querySelector('#councilMeetingArchive').hidden")
def _notes_tab(page):
    page.locator("#councilMeetingTabNotes").click()
    page.wait_for_function("() => document.querySelector('#councilMeetingTabNotes').getAttribute('aria-selected') === 'true' && !document.querySelector('#councilMeetingPanelNotes').hidden")
def _select(page, index):
    page.locator("#councilMeetingArchive .council-book-check").nth(index).check()
def _fill_meeting(page, title="주민 민원 회의", content="강당 사용과 예산을 논의했습니다."):
    page.locator("#councilMeetingForm [name=title]").fill(title)
    page.locator("#councilMeetingForm [name=content]").fill(content)
def _generate_summary(page):
    page.locator("#councilMeetingGenerate").click()
    page.wait_for_function(
        "() => document.querySelector('#councilMeetingOutput').value.indexOf('회의 요약') >= 0"
        " && !document.querySelector('#councilMeetingGenerate').disabled")
def _generate_book(page):
    page.locator("#councilBookGenerate").click()

def _book_done(page):
    page.wait_for_function(
        "() => !document.querySelector('#councilBookGenerate').disabled"
        " && !document.querySelector('#councilBookResult').hidden"
        " && !document.querySelector('#councilBookFactResult').hidden", timeout=15000)

def _selected_text(page):
    return page.evaluate("() => ['councilMeetingTabNotes', 'councilMeetingTabBook'].map(id => document.getElementById(id).getAttribute('aria-selected'))")

def test_archive_tab_opens_first_screen_and_tabs_have_roles(browser):
    with _open(browser, 390, files=_shelf()) as (page, state):
        _tool(page, "meeting")
        _wait_records(page, 5)
        roles = page.evaluate("""() => ({
            role: document.querySelector('#councilMeetingTabs').getAttribute('role'),
            items: Array.from(document.querySelectorAll('#councilMeetingTabs [role="tab"]')).map(t => ({
                id: t.id, text: t.innerText.trim(), sel: t.getAttribute('aria-selected'),
                controls: t.getAttribute('aria-controls'), tabindex: t.getAttribute('tabindex') })),
            notesRole: document.querySelector('#councilMeetingPanelNotes').getAttribute('role'),
            notesLabel: document.querySelector('#councilMeetingPanelNotes').getAttribute('aria-labelledby'),
            bookRole: document.querySelector('#councilMeetingArchive').getAttribute('role'),
            bookLabel: document.querySelector('#councilMeetingArchive').getAttribute('aria-labelledby'),
            formShown: !!document.querySelector('#councilMeetingForm').getClientRects().length,
            archiveHidden: document.querySelector('#councilMeetingArchive').hidden,
        })""")
        assert roles["role"] == "tablist", roles
        assert [t["text"] for t in roles["items"]] == [TAB_NOTE, TAB_BOOK], roles
        assert roles["items"][0]["sel"] == "true" and roles["items"][0]["tabindex"] == "0", roles
        assert roles["items"][1]["sel"] == "false" and roles["items"][1]["tabindex"] == "-1", roles
        assert roles["items"][0]["controls"] == "councilMeetingPanelNotes", roles
        assert roles["items"][1]["controls"] == "councilMeetingArchive", roles
        assert roles["notesRole"] == "tabpanel" and roles["notesLabel"] == roles["items"][0]["id"], roles
        assert roles["bookRole"] == "tabpanel" and roles["bookLabel"] == roles["items"][1]["id"], roles
        assert roles["formShown"] and roles["archiveHidden"], roles
        _book_tab(page)
        first = page.evaluate("""() => {
            const inside = (el) => { const r = el.getBoundingClientRect();
                return r.top >= 0 && r.bottom <= innerHeight && r.width > 0 && r.height > 0; };
            const arc = document.querySelector('#councilMeetingArchive');
            const fold = document.querySelector('#councilBookPeriodMore');
            const rows = Array.from(arc.children[0].children).map(n => n.id || n.tagName);
            return {
                title: arc.querySelector('h3').innerText.trim(),
                count: arc.querySelectorAll('.council-book-check').length,
                firstRecord: inside(arc.querySelector('.council-book-check')),
                generate: inside(document.querySelector('#councilBookGenerate')),
                foldOpen: fold.open, foldLabel: fold.querySelector('summary').innerText.trim(),
                foldDir: getComputedStyle(fold.querySelector('summary'), '::after').content,
                startShown: document.querySelector('#councilBookStart').checkVisibility(),
                statusShown: document.querySelector('#councilBookPeriodStatus').getClientRects().length > 0,
                rows,
            };
        }""")
        assert first["title"] == "저장된 회의 기록" and first["count"] == 5, first
        assert first["firstRecord"] and first["generate"], first
        assert first["foldOpen"] is False and first["foldLabel"] == "기간으로 고르기", first
        assert first["foldDir"].strip('"') == "▼", first
        assert first["startShown"] is False and first["statusShown"] is True, first
        # #10640 7: 기록을 열지 못했을 때 보이는 안내 자리가 목록 맨 위에 더 있다.
        assert first["rows"] == ["H3", "councilMeetingArchiveNotice", "councilBookPeriodMore",
                                 "councilBookPeriodStatus", "DIV", "UL",
                                 "councilBookMoveStatus"], first["rows"]
        page.locator("#councilBookPeriodMore summary").click()
        opened = page.evaluate("""() => { const fold = document.querySelector('#councilBookPeriodMore');
            return { open: fold.open, dir: getComputedStyle(fold.querySelector('summary'), '::after').content,
                     startShown: document.querySelector('#councilBookStart').checkVisibility(),
                     statusOutside: !fold.contains(document.querySelector('#councilBookPeriodStatus')) }; }""")
        assert opened == {"open": True, "dir": '"▲"', "startShown": True, "statusOutside": True}, opened

def test_keyboard_moves_tabs_and_a_scrolled_away_click_brings_the_row_back(browser):
    with _open(browser, 390, files=_shelf()) as (page, state):
        _tool(page, "meeting")
        _wait_records(page, 5)
        page.locator("#councilMeetingTabNotes").focus()
        page.keyboard.press("ArrowRight")
        page.wait_for_function("() => document.activeElement.id === 'councilMeetingTabBook'")
        assert _selected_text(page) == ["false", "true"]
        assert page.locator("#councilMeetingArchive").is_visible()
        page.keyboard.press("Home")
        page.wait_for_function("() => document.activeElement.id === 'councilMeetingTabNotes'")
        assert _selected_text(page) == ["true", "false"]
        page.keyboard.press("End")
        page.wait_for_function("() => document.activeElement.id === 'councilMeetingTabBook'")
        assert page.locator("#councilMeetingTabBook").get_attribute("aria-selected") == "true"
        page.keyboard.press("ArrowRight")
        page.wait_for_function("() => document.activeElement.id === 'councilMeetingTabNotes'")
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("() => document.activeElement.id === 'councilMeetingTabBook'")
        tabindex = page.evaluate("() => ['councilMeetingTabNotes','councilMeetingTabBook']"
                                 ".map(id => document.getElementById(id).tabIndex)")
        assert tabindex == [-1, 0], tabindex
        # a press while the page is scrolled away from the tab row brings the row back
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        assert page.evaluate("window.scrollY") > 100
        page.evaluate("document.querySelector('#councilMeetingTabNotes').click()")
        page.wait_for_function("() => document.querySelector('#councilMeetingTabNotes').getAttribute('aria-selected') === 'true'")
        pos = page.evaluate("""() => { const r = document.querySelector('#councilMeetingTabs').getBoundingClientRect();
            return { top: r.top, bottom: r.bottom, h: innerHeight }; }""")
        assert -EDGE_TOLERANCE <= pos["top"] and pos["bottom"] <= pos["h"], pos

def test_state_survives_tab_switches(browser):
    with _open(browser, 390, files=_shelf()) as (page, state):
        _tool(page, "meeting")
        _wait_records(page, 5)
        _fill_meeting(page)
        _generate_summary(page)
        summary = page.locator("#councilMeetingOutput").input_value()
        _book_tab(page)
        _select(page, 0)
        _select(page, 2)
        # move the third record up one place; that order is the book order
        page.locator("#councilMeetingArchive .council-archive-item").nth(2).locator(".council-record-move").first.click()
        order = page.evaluate("() => Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check'))"
                              ".map(c => c.value)")
        assert order == ["m1", "m3", "m2", "m4", "m5"], order
        page.locator("#councilBookPeriodMore summary").click()
        page.locator("#councilBookStart").fill("2026-11-01")
        page.locator("#councilBookEnd").fill("2026-11-30")
        _notes_tab(page)
        assert page.locator("#councilMeetingForm [name=title]").input_value() == "주민 민원 회의"
        assert page.locator("#councilMeetingForm [name=content]").input_value() == "강당 사용과 예산을 논의했습니다."
        assert page.locator("#councilMeetingOutput").input_value() == summary
        _book_tab(page)
        kept = page.evaluate("""() => ({
            order: Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check')).map(c => c.value),
            chosen: Array.from(document.querySelectorAll('#councilMeetingArchive .council-book-check:checked')).map(c => c.value),
            start: document.querySelector('#councilBookStart').value,
            end: document.querySelector('#councilBookEnd').value,
            open: document.querySelector('#councilBookPeriodMore').open,
            count: document.querySelector('#councilBookSelectedCount').innerText.trim(),
        })""")
        assert kept["order"] == ["m1", "m3", "m2", "m4", "m5"], kept
        assert sorted(kept["chosen"]) == ["m1", "m3"], kept
        assert kept["start"] == "2026-11-01" and kept["end"] == "2026-11-30" and kept["open"] is True, kept
        assert kept["count"] == "2건 선택됨", kept

def test_meeting_tab_busy_label_and_hidden_textarea_height(browser):
    with _open(browser, 390, files=_shelf(), chat_delay={"meeting": 0.6}, meeting_answer=LONG_SUMMARY) as (page, state):
        _tool(page, "meeting")
        _wait_records(page, 5)
        _fill_meeting(page)
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_function("() => !document.querySelector('#councilMeetingTabNotes .council-meeting-tab-busy').hidden")
        busy = page.evaluate("""() => ({
            notes: document.querySelector('#councilMeetingTabNotes').innerText.replace(/\\s+/g, ' ').trim(),
            book: document.querySelector('#councilMeetingTabBook').innerText.replace(/\\s+/g, ' ').trim(),
            small: parseFloat(getComputedStyle(document.querySelector('#councilMeetingTabNotes .council-meeting-tab-busy')).fontSize)
                   < parseFloat(getComputedStyle(document.querySelector('#councilMeetingTabNotes')).fontSize),
        })""")
        assert "만드는 중" in busy["notes"] and "만드는 중" not in busy["book"] and busy["small"], busy
        # move to the 활동집 tab while it builds: the work goes on and the label stays
        _book_tab(page)
        assert "만드는 중" in page.locator("#councilMeetingTabNotes").inner_text()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingOutput').value.indexOf('회의 요약') >= 0"
            " && !document.querySelector('#councilMeetingGenerate').disabled")
        page.wait_for_function("() => document.querySelector('#councilMeetingTabNotes .council-meeting-tab-busy').hidden")
        assert "만드는 중" not in page.locator("#councilMeetingTabNotes").inner_text()
        _notes_tab(page)
        size = page.evaluate("""() => {
            const out = document.querySelector('#councilMeetingOutput');
            return { style: parseFloat(out.style.height), scroll: out.scrollHeight, length: out.value.length };
        }""")
        assert size["length"] > 200 and size["scroll"] > 96, size
        assert abs(size["style"] - max(96, size["scroll"])) <= 2, size

def test_saved_notice_offers_activity_book_and_ticks_only_after_the_click(browser):
    with _open(browser, 390, files=_shelf()) as (page, state):
        _tool(page, "meeting")
        _wait_records(page, 5)
        _fill_meeting(page, title="겨울 독서 행사", content="독서 행사 준비를 논의했습니다.")
        _generate_summary(page)
        page.locator("#councilMeetingSave").click()
        page.wait_for_function("() => document.querySelector('#councilMeetingBookGo') !== null")
        page.wait_for_function(
            "() => document.querySelectorAll('#councilMeetingArchive .council-book-check').length === 6")
        notice = page.evaluate("""() => ({
            text: document.querySelector('#councilMeetingNotice').innerText,
            go: document.querySelector('#councilMeetingBookGo').innerText.trim(),
            shown: !!document.querySelector('#councilMeetingBookGo').getClientRects().length,
            ticked: document.querySelectorAll('#councilMeetingArchive .council-book-check:checked').length,
        })""")
        assert "내 기록에 저장했습니다 —" in notice["text"] and notice["go"] == "활동집 만들기", notice
        assert notice["shown"] and notice["ticked"] == 0, notice
        page.locator("#councilMeetingBookGo").click()
        page.wait_for_function(
            "() => document.querySelector('#councilMeetingTabBook').getAttribute('aria-selected') === 'true'"
            " && !document.querySelector('#councilMeetingArchive').hidden")
        assert page.locator("#councilMeetingPanelNotes").is_hidden()
        names = page.locator("#councilMeetingArchive .council-archive-name").all_inner_texts()
        assert any("겨울 독서 행사" in name for name in names), names
        # #10640 5: 이 단추로 온 순간에만 방금 저장한 회의가 골라진다(누르기 전에는 0건).
        assert page.locator("#councilMeetingArchive .council-book-check:checked").count() == 1
        assert page.locator("#councilBookSelectedCount").inner_text().strip() == "1건 선택됨"

def test_book_tab_busy_label_and_draft_stay_across_tabs(browser):
    with _open(browser, 390, files=_shelf(), chat_delay={"book": 0.4}) as (page, state):
        _tool(page, "meeting")
        _wait_records(page, 5)
        _book_tab(page)
        _select(page, 0)
        _select(page, 1)
        _generate_book(page)
        page.wait_for_function("() => !document.querySelector('#councilMeetingTabBook .council-meeting-tab-busy').hidden")
        assert "만드는 중" in page.locator("#councilMeetingTabBook").inner_text()
        _notes_tab(page)
        assert "만드는 중" in page.locator("#councilMeetingTabBook").inner_text()
        _book_done(page)
        page.wait_for_function("() => document.querySelector('#councilMeetingTabBook .council-meeting-tab-busy').hidden")
        assert "만드는 중" not in page.locator("#councilMeetingTabBook").inner_text()
        _book_tab(page)
        draft = page.locator("#councilBookOutput").input_value()
        assert "가을 의정 활동집" in draft
        assert page.locator("#councilBookNotes").is_visible()
        _notes_tab(page)
        _book_tab(page)
        assert page.locator("#councilBookOutput").input_value() == draft
        assert "강당 사용 시간 확인" in page.locator("#councilBookNotes").inner_text()
        assert page.locator("#councilMeetingArchive .council-book-check:checked").count() == 2

def test_search_opens_the_matching_tab(browser):
    with _open(browser, 1280, files=_shelf()) as (page, state):
        _wait_records(page, 5)
        for term, tab in (("활동집", "book"), ("의정보고서", "book"), ("회의록", "notes"), ("회의", "notes")):
            box = page.locator("#councilSearch")
            box.fill(term)
            box.press("Enter")
            page.wait_for_function(
                "t => document.querySelector('#councilMeetingTab' + (t === 'book' ? 'Book' : 'Notes'))"
                ".getAttribute('aria-selected') === 'true'", arg=tab)
            assert page.locator("html").get_attribute("data-active-tool") == "meeting", term
            assert page.locator("#councilMeetingArchive").is_visible() == (tab == "book"), term
            assert page.locator("#councilMeetingPanelNotes").is_visible() == (tab == "notes"), term
            page.locator("#councilBack").click()
            page.wait_for_function("() => document.querySelector('#councilMeetingBody').hidden")

def test_empty_records_offer_the_first_tab(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "meeting")
        page.wait_for_function("() => document.querySelector('#councilMeetingArchive .council-empty') !== null")
        _book_tab(page)
        empty = page.evaluate("""() => { const b = document.querySelector('#councilBookGoNotes');
            return { empty: document.querySelector('#councilMeetingArchive .council-empty').innerText.trim(),
                     hint: document.querySelector('#councilMeetingArchive .council-empty-hint').innerText.trim(),
                     go: b.innerText.trim(), shown: !!b.getClientRects().length,
                     h: b.getBoundingClientRect().height,
                     after: b.previousElementSibling.className }; }""")
        assert empty["empty"] == "저장된 회의 기록이 없습니다." and empty["hint"] == "초안을 만든 뒤 저장하면 여기 모입니다.", empty
        assert empty["go"] == "회의 정리하기" and empty["shown"] and empty["h"] >= TOUCH_MIN, empty
        assert empty["after"] == "council-empty-hint", empty
        page.locator("#councilBookGoNotes").click()
        page.wait_for_function("() => document.querySelector('#councilMeetingTabNotes').getAttribute('aria-selected') === 'true'")
        assert page.locator("#councilMeetingForm").is_visible()
        assert page.locator("#councilMeetingArchive").is_hidden()

def rgba(value):
    value = value.strip().lower()
    if value == "transparent":
        return [0, 0, 0, 0]
    vals = [float(v) for v in re.findall(r"[-+]?(?:\d*\.)?\d+", value)]
    if value.startswith("color(srgb"):
        return [*vals[:3], vals[3] if len(vals) > 3 else 1]
    return [*[v / 255 for v in vals[:3]], vals[3] if len(vals) > 3 else 1]

def contrast(ink, surface, under="rgb(255, 255, 255)"):
    def comp(a, b):
        return [a[i] * a[3] + b[i] * (1 - a[3]) for i in range(3)]

    def lum(rgb):
        def ch(v):
            return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
        return sum(c * ch(v) for c, v in zip((.2126, .7152, .0722), rgb))

    bg = comp(rgba(surface), comp(rgba(under), [1, 1, 1]))
    fg = comp(rgba(ink), bg)
    x, y = lum(fg), lum(bg)
    return (max(x, y) + .05) / (min(x, y) + .05)


_HELPERS_JS = """
    const underOf = (node) => { let n = node; while (n && n.nodeType === 1) {
        const bg = getComputedStyle(n).backgroundColor;
        if (bg && bg !== 'transparent' && bg !== 'rgba(0, 0, 0, 0)') return bg; n = n.parentElement; }
        return 'rgb(255, 255, 255)'; };
    const pick = (el, withBusy) => { const cs = getComputedStyle(el), r = el.getBoundingClientRect();
        const busy = el.querySelector('.council-meeting-tab-busy'), was = busy ? busy.hidden : null;
        if (busy && withBusy) busy.hidden = false;
        const bs = busy ? getComputedStyle(busy) : null;
        const out = {h: r.height, w: r.width, color: cs.color, bg: cs.backgroundColor, under: underOf(el.parentElement)};
        if (bs) { out.busyColor = bs.color; out.busySize = parseFloat(bs.fontSize); out.size = parseFloat(cs.fontSize); out.busyShown = busy.getClientRects().length > 0; }
        if (busy) busy.hidden = was; return out; };
"""
_LAYOUT_TABS = """() => {""" + _HELPERS_JS + """
    const overflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
    const wrap = document.createElement('div'); wrap.className = 'council-sns-tabs';
    wrap.style.cssText = 'position:absolute;left:-9999px;top:0;width:320px';
    const probe = document.createElement('button'); probe.type = 'button'; probe.className = 'council-sns-tab active';
    probe.setAttribute('aria-pressed', 'true'); probe.textContent = '블로그';
    wrap.appendChild(probe); document.body.appendChild(wrap);
    const ps = getComputedStyle(probe), sel = document.querySelector('#councilMeetingTabBook'), ss = getComputedStyle(sel);
    const sameLook = ps.backgroundColor === ss.backgroundColor && ps.color === ss.color
        && ps.borderTopColor === ss.borderTopColor && ps.fontWeight === ss.fontWeight && ps.borderRadius === ss.borderRadius;
    wrap.parentNode.removeChild(wrap);
    return { overflow: overflow, sameLook: sameLook, tabs: [pick(sel, true), pick(document.querySelector('#councilMeetingTabNotes'), true)],
             goNotes: pick(document.querySelector('#councilBookGoNotes'), false) };
}"""
_LAYOUT_NOTICE_GO = """() => {""" + _HELPERS_JS + """
    return { overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
             noticeGo: pick(document.querySelector('#councilMeetingBookGo'), false) };
}"""

def test_tabs_and_new_buttons_layout_and_contrast_in_five_styles(browser):
    with _open(browser, 360) as (page, state):
        _tool(page, "meeting")
        page.wait_for_function("() => document.querySelector('#councilMeetingArchive .council-empty') !== null")
        _book_tab(page)
        # empty shelf: the 활동집 tab holds 저장된 회의 기록 + 회의 정리하기
        for width in (360, 390, 820, 1280):
            page.set_viewport_size({"width": width, "height": HEIGHTS[width]})
            for style in STYLES:
                page.evaluate("s => { document.documentElement.dataset.style = s; }", style)
                m = page.evaluate(_LAYOUT_TABS)
                assert m["overflow"] <= 0, (width, style, m)
                assert m["sameLook"], (width, style, m)
                for b in m["tabs"]:
                    assert b["h"] >= TOUCH_MIN and b["w"] >= TOUCH_MIN, (width, style, b)
                    assert b["size"] == 16 and b["busySize"] < b["size"], (width, style, b)
                    assert b["busyShown"], (width, style, b)
                    assert contrast(b["color"], b["bg"], b["under"]) >= CONTRAST_MIN, (width, style, b)
                    assert contrast(b["busyColor"], b["bg"], b["under"]) >= CONTRAST_MIN, (width, style, b)
                go = m["goNotes"]
                assert go["h"] >= TOUCH_MIN, (width, style, go)
                assert contrast(go["color"], go["bg"], go["under"]) >= CONTRAST_MIN, (width, style, go)
        _notes_tab(page)
        _fill_meeting(page, title="겨울 독서 행사", content="독서 행사 준비를 논의했습니다.")
        _generate_summary(page)
        page.locator("#councilMeetingSave").click()
        page.wait_for_function("() => document.querySelector('#councilMeetingBookGo') !== null")
        for width in (360, 390, 820, 1280):
            page.set_viewport_size({"width": width, "height": HEIGHTS[width]})
            for style in STYLES:
                page.evaluate("s => { document.documentElement.dataset.style = s; }", style)
                m = page.evaluate(_LAYOUT_NOTICE_GO)
                assert m["overflow"] <= 0, (width, style, m)
                b = m["noticeGo"]
                assert b["h"] >= TOUCH_MIN, (width, style, b)
                assert contrast(b["color"], b["bg"], b["under"]) >= CONTRAST_MIN, (width, style, b)
_SNS_TABS_JS = """() => { const tabs = Array.from(document.querySelectorAll('.council-sns-tabs .council-sns-tab'));
    return {checks: document.querySelectorAll('.council-sns-tab-check').length,
            rows: new Set(tabs.map(t => Math.round(t.getBoundingClientRect().top))).size,
            tabs: tabs.map(t => ({h: t.getBoundingClientRect().height, font: parseFloat(getComputedStyle(t).fontSize)}))}; }"""


def test_sns_phone_tabs_stay_on_one_line_and_error_marker_beside_the_first_line(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        page.locator("#councilSnsForm [name=event]").fill("주민 정원 사업 설명회")
        page.locator("#councilSnsForm [name=content]").fill("정원 사업 신청 방법 안내")
        page.locator("#councilSnsGenerateAll").click()
        page.wait_for_function("() => document.querySelectorAll('.council-sns-tab-check').length === 3"
                               " && !document.querySelector('#councilSnsGenerateAll').disabled")
        for width in (390, 360):
            page.set_viewport_size({"width": width, "height": HEIGHTS[width]})
            m = page.evaluate(_SNS_TABS_JS)
            assert m["checks"] == 3 and m["rows"] == 1, (width, m)
            assert all(t["font"] == 16 and t["h"] >= TOUCH_MIN for t in m["tabs"]), (width, m)
        # a ✓ that comes or goes never changes the number of rows
        page.locator("#councilSnsEdit").click()
        page.locator("#councilSnsOutput").fill("")
        page.wait_for_function("() => document.querySelectorAll('.council-sns-tab-check').length === 2")
        m = page.evaluate(_SNS_TABS_JS)
        assert m["checks"] == 2 and m["rows"] == 1, m
        # #10580 나: the '!' sits beside the first line of a wrapped error notice
        page.set_viewport_size({"width": 390, "height": HEIGHTS[390]})
        page.locator("#councilBack").click()
        _tool(page, "meeting")
        state["fail_chat"]["meeting"] = 1
        _fill_meeting(page)
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_function("() => document.querySelector('#councilMeetingNotice').dataset.tone === 'error'")
        marker = page.evaluate("""() => { const line = document.querySelector('#councilMeetingNotice');
            const rng = document.createRange(); rng.selectNodeContents(line.firstChild);
            const before = getComputedStyle(line, '::before');
            return {align: before.alignSelf, row: before.gridRowStart, col: before.gridColumnStart,
                    textH: rng.getBoundingClientRect().height}; }""")
        assert marker["align"] == "start" and marker["row"] == "1" and marker["col"] == "1", marker
        assert marker["textH"] >= 40, marker
