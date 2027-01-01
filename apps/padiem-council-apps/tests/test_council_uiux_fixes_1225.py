"""#10424: 계정 메뉴, 활동집 초안과 확인 글, 저장 목록을 실제 화면에서 확인한다."""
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
except ImportError:
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = STATIC.parents[1] / "padiem-chat" / "static"
PORT = 9475
BASE = f"http://127.0.0.1:{PORT}/apps/council/"
FILES = "/api/projects/test-council/files"
BODY = (
    "겨울 독서 한마당 활동집\n\n1장. 행사 준비\n\n"
    "주민센터 강당에서 겨울 독서 한마당을 열기로 했습니다.\n\n"
    "2장. 프로그램\n\n그림책 읽기와 도서 나눔을 준비했습니다."
)
CHECKS = "\n\n[확인할 곳]\n1장: 강당 사용 시간 확인\n2장: 나눔 도서 수량 확인"
HEIGHTS = {360: 780, 390: 844, 768: 1024, 820: 1180, 1024: 768, 1280: 900, 1920: 1080}


class _StaticHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/apps/council/":
            target = STATIC / "index.html"
        elif path.startswith("/apps/council/static/"):
            target = (STATIC / path.partition("/static/")[2]).resolve()
            if not target.is_relative_to(STATIC):
                self.send_error(404)
                return
        elif path in ("/padiem-tokens.css", "/padiem-themes.css"):
            target = THEMES / path[1:]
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


@pytest.fixture(scope="module")
def browser():
    with ThreadingHTTPServer(("127.0.0.1", PORT), _StaticHandler) as server:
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
            thread.join(timeout=5)


def _record(kind, key, name, **dates):
    return {"doc_kind": kind, "id": key, "name": name, "country": "kr", "media_type": "text/plain", **dates}


def _mock(route, state):
    req = route.request
    url = urlsplit(req.url)
    if url.netloc != f"127.0.0.1:{PORT}":
        route.abort()
        return
    path = url.path
    if not path.startswith("/api/"):
        route.continue_()
        return
    data = {}
    if path == "/api/chat/stream":
        raw = req.post_data or ""
        if "[초안]" in raw:
            answer = state["fact"]
        elif "다음은 사용자가 선택한 활동 기록 본문입니다" in raw:
            answer = state["draft"]
        else:
            answer = "겨울 독서 한마당에 오신 주민 여러분, 반갑습니다."
        body = "data: " + json.dumps({"delta": answer}, ensure_ascii=False) + '\n\nevent: done\ndata: {"done":true}\n\n'
        route.fulfill(content_type="text/event-stream", body=body)
        return
    if path == "/api/auth/status":
        data = {"authenticated": True, "member_grade": "pro", "user": {"name": "시험"}}
    elif path == "/api/account/model-selection":
        data = {"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"}
    elif path == "/api/projects":
        data = {"projects": [{"id": "test-council", "name": "의원3종"}]}
    elif path == FILES and req.method == "POST":
        saved = req.post_data_json
        state["saves"].append(saved)
        key = f"new-{len(state['saves'])}"
        record = _record(saved.get("doc_kind"), key, saved["name"], created_at="2026-12-25T02:00:00Z")
        record.update(media_type=saved["media_type"], content_chars=len(saved["text"]))
        state["records"].append(record)
        state["contents"][key] = saved["text"]
        data = {"file": record}
    elif path == FILES:
        data = {"files": state["records"]}
    elif path.startswith(FILES + "/"):
        key = path.rsplit("/", 1)[1]
        file = next(f for f in state["records"] if f["id"] == key)
        data = {"file": {**file, "content": state["contents"][key]}}
    route.fulfill(json=data)


@contextmanager
def _open(browser, width, records=(), style="light"):
    ctx = browser.new_context(viewport={"width": width, "height": HEIGHTS[width]}, locale="ko-KR",
                              timezone_id="Asia/Seoul", reduced_motion="reduce")
    try:
        state = {
            "records": [
                _record("meeting", "m1", "행사 준비.txt", created_at="2026-12-01"),
                _record("meeting", "m2", "프로그램 회의.txt", created_at="2026-12-02"),
                *records,
            ],
            "contents": {"m1": "강당에서 행사를 엽니다.", "m2": "그림책 읽기와 도서 나눔을 준비합니다."},
            "saves": [], "draft": BODY + CHECKS, "fact": BODY + CHECKS + "\n\n고친 곳: 2",
        }
        ctx.set_default_timeout(6000)
        ctx.route("**/*", lambda route: _mock(route, state))
        ctx.add_init_script(f"localStorage.setItem('padiem-council-style', '{style}')")
        page = ctx.new_page()
        page.goto(BASE)
        page.locator("#councilAuthAction", has_text="내 계정").wait_for()
        page.wait_for_function("document.querySelectorAll('.council-book-check').length === 2")
        page.evaluate("document.fonts.ready")
        assert page.locator("html").get_attribute("data-style") == style
        yield page, state
    finally:
        ctx.close()


def _tool(page, tool):
    page.locator(f'button.council-card-select[data-tool="{tool}"]').first.click()
    page.locator(f'html[data-active-tool="{tool}"] #councilBack').wait_for()


def _account_position(page):
    page.evaluate("window.scrollTo(0, 0)")
    overflow = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    before = page.evaluate(overflow)
    page.locator("#councilAuthAction").click()
    page.locator("#councilAccountMenu").wait_for()
    boxes = page.evaluate("""() => {
        const rect = id => document.getElementById(id).getBoundingClientRect();
        const link = document.getElementById('councilAccountLogout');
        const r = link.getBoundingClientRect();
        return {button: rect('councilAuthAction'), menu: rect('councilAccountMenu'),
                hit: document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === link};
    }""")
    return {**boxes, "overflowChange": page.evaluate(overflow) - before}


def _generate_book(page):
    # #10580: records and the draft live in the 활동집 tab.
    if page.locator("#councilMeetingTabBook").get_attribute("aria-selected") != "true":
        page.locator("#councilMeetingTabBook").click()
    for checkbox in page.locator(".council-book-check").all():
        checkbox.check()
    page.locator("#councilBookGenerate").click()
    page.wait_for_function("""() => !document.querySelector('#councilBookGenerate').disabled &&
        !document.querySelector('#councilBookFactResult').hidden""", timeout=15000)


def _book_state(page):
    return page.evaluate("""() => {
        const field = document.getElementById('councilBookOutput');
        const visibleText = id => {
            const line = document.getElementById(id);
            return line.getClientRects().length ? line.innerText : '';
        };
        return {body: field.value, height: field.clientHeight, scroll: field.scrollHeight,
                notes: visibleText('councilBookNotes'), fact: visibleText('councilBookFactResult')};
    }""")


def _save_book(page):
    page.locator("#councilBookSave").click()
    page.locator("#councilBookSave", has_text="저장됨").wait_for()
    page.wait_for_function("document.querySelector('#councilBookSave').textContent !== '저장됨'")


def _manuscripts(kind):
    prefix = "축사" if kind == "speech" else "SNS"
    records = [
        _record(kind, f"row{i}", f"{prefix}_행사{i:02}.txt", created_at=f"2026-12-{i:02}T10:00:00Z")
        for i in range(1, 13)
    ]
    records[1]["updated_at"] = "2026-12-18T11:00:00+09:00"
    return records


def _save_new(page, kind):
    prefix = "#council" + kind.capitalize()
    listing = page.locator(prefix + "Saved")
    listing.locator(".council-saved-more").wait_for()
    page.locator(prefix + "Form [name=event]").fill("겨울 독서 한마당")
    if kind == "sns":
        page.locator(prefix + "Form [name=content]").fill("그림책 읽기와 도서 나눔")
    page.locator(prefix + "Generate").click()
    old = listing.locator(".council-saved-open").first.element_handle()
    page.locator(prefix + "Save").click()
    page.wait_for_function("node => !node.isConnected", arg=old)
    return listing


@pytest.mark.parametrize("style", ["light", "classic", "modern", "dark", "minimal"])
@pytest.mark.parametrize("width", HEIGHTS)
def test_account_menu_stays_under_button_and_logout_is_reachable(browser, width, style):
    with _open(browser, width, style=style) as (page, _):
        positions = {}
        for tool in ("home", "speech", "sns", "meeting"):
            if tool != "home":
                _tool(page, tool)
            positions[tool] = _account_position(page)
            page.locator("#councilAuthAction").click()
            if tool != "home":
                page.locator("#councilBack").click()
        for tool, pos in positions.items():
            button, menu = pos["button"], pos["menu"]
            assert 0 <= menu["left"] < menu["right"] <= width, (tool, pos)
            assert 0 <= menu["top"] < menu["bottom"] <= HEIGHTS[width], (tool, pos)
            assert 0 <= menu["top"] - button["bottom"] <= 16, (tool, pos)
            assert menu["left"] < button["right"] and button["left"] < menu["right"], (tool, pos)
            assert pos["hit"] and pos["overflowChange"] <= 0, (tool, pos)
            if width in (360, 390):
                # 수정 전 휴대폰에서 잰 메뉴 네 변. 머리줄 오른쪽 여백은 14px이다.
                edges = [menu[edge] for edge in ("left", "top", "right", "bottom")]
                assert edges == pytest.approx([width - 154, 100, width - 14, 162], abs=1), (tool, pos)


def _assert_draft(current, original):
    assert current["body"] == original["body"] == BODY
    assert current["height"] > 0 and current["height"] >= current["scroll"] - 2, current
    assert current["notes"] == original["notes"]
    assert current["fact"] == original["fact"]


@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("save", [False, True], ids=["unsaved", "saved"])
def test_checks_follow_the_draft_on_save_and_return(browser, width, save):
    with _open(browser, width) as (page, state):
        _tool(page, "meeting")
        _generate_book(page)
        original = _book_state(page)
        assert "강당 사용 시간 확인" in original["notes"] and "나눔 도서 수량 확인" in original["notes"]
        # #10641: 초안과 대조본의 본문이 같으므로 화면 숫자는 0곳이다.
        assert original["fact"] == "원문과 대조했습니다"
        _assert_draft(original, original)
        if save:
            _save_book(page)
            assert len(state["saves"]) == 1
            assert state["saves"][0]["doc_kind"] == "book"
            assert state["saves"][0]["text"] == BODY
            assert page.locator(".council-book-open").count() == 1
            _assert_draft(_book_state(page), original)
            assert page.locator("#councilBookSave").inner_text() == "내 기록에 저장"
        page.locator("#councilBack").click()
        _tool(page, "meeting")
        _assert_draft(_book_state(page), original)
        assert page.locator("#councilBookSave").inner_text() == "내 기록에 저장"
        assert len(state["saves"]) == int(save)


@pytest.mark.parametrize("width", [390, 1280])
def test_new_and_reopened_books_replace_both_check_lines(browser, width):
    old = _record("book", "old", "활동집 - 봄.txt")
    with _open(browser, width, [old]) as (page, state):
        state["contents"]["old"] = "봄 행사\n\n[확인할 곳]\n1장: 봄 행사 날짜 확인"
        _tool(page, "meeting")
        _generate_book(page)
        assert "강당 사용 시간 확인" in _book_state(page)["notes"]
        page.locator(".council-book-open").click()
        page.wait_for_function("document.querySelector('#councilBookOutput').value === '봄 행사'")
        reopened = _book_state(page)
        state["draft"] = "새 활동집"
        state["fact"] = "새 활동집\n\n고친 곳: 0"
        _generate_book(page)
        new = _book_state(page)
        assert new["body"] == "새 활동집" and not new["notes"]
        assert new["fact"] == "원문과 대조했습니다"
        assert "봄 행사 날짜 확인" in reopened["notes"]
        assert "강당 사용 시간 확인" not in reopened["notes"]
        assert not reopened["fact"]


@pytest.mark.parametrize("kind", ["speech", "sns"])
def test_saved_manuscript_heads_the_first_ten_and_more_continues_in_order(browser, kind):
    records = _manuscripts(kind)
    with _open(browser, 390, records) as (page, state):
        _tool(page, kind)
        listing = _save_new(page, kind)
        saved, = [row for row in state["saves"] if row.get("doc_kind") == kind]
        rows = listing.locator(".council-saved-open")
        more = listing.get_by_role("button", name="더 보기")
        assert rows.count() == 10 and more.is_visible()
        first = rows.evaluate_all("rows => rows.map(row => row.title)")
        more.click()
        assert rows.count() == 13 and not more.count()
        # 두 번째 글은 작성일은 이르지만 나중에 고쳤다.
        expected = [saved["name"], records[1]["name"], *[r["name"] for r in records[:1:-1]], records[0]["name"]]
        assert first == expected[:10]
        assert rows.evaluate_all("rows => rows.map(row => row.title)") == expected


def test_books_sort_by_last_change_but_meetings_keep_chapter_order(browser):
    books = [
        _record("book", "a", "봄.txt", created_at="2026-04-01"),
        _record("book", "b", "여름.txt", created_at="2026-06-01", updated_at="2026-12-01T09:30:00+09:00"),
        _record("book", "c", "가을.txt", created_at="2026-12-01T00:20:00Z"),
    ]
    with _open(browser, 1280, books) as (page, _):
        _tool(page, "meeting")
        assert page.locator(".council-book-check").evaluate_all("rows => rows.map(r => r.value)") == ["m1", "m2"]
        assert page.locator(".council-book-open").all_text_contents() == [
            "여름 · 2026-12-01", "가을 · 2026-12-01", "봄 · 2026-04-01",
        ]


@pytest.mark.parametrize("kind", ["speech", "sns", "book"])
def test_unreadable_and_missing_dates_use_reverse_server_order(browser, kind):
    records = [
        _record(kind, "a", "가.txt", created_at="2026-04-02"),
        _record(kind, "b", "나.txt", updated_at="unknown"),
        _record(kind, "c", "다.txt", created_at="2026-04-01"),
        _record(kind, "d", "라.txt"),
    ]
    with _open(browser, 390, records) as (page, _):
        _tool(page, "meeting" if kind == "book" else kind)
        if kind == "book":
            titles = page.locator(".council-book-open").evaluate_all("rows => rows.map(row => row.title)")
        else:
            rows = page.locator(f"#council{kind.capitalize()}Saved .council-saved-open")
            rows.first.wait_for()
            titles = rows.evaluate_all("rows => rows.map(row => row.title)")
        assert titles == ["라.txt", "가.txt", "나.txt", "다.txt"]
