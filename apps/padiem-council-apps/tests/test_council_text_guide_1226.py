"""#10425: 실제 도구 화면에서 요청 글, 회의 기록과 결과 안내를 검증한다."""
from __future__ import annotations

import io
import json
import re
import zipfile
from xml.etree import ElementTree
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
SUMMARY = "### 1. 회의 요약\n겨울 독서 행사 준비를 논의했습니다.\n\n## 2. 주요 논의사항\n- 강당 사용\n- 책 나눔"
PLAIN = "1. 회의 요약\n겨울 독서 행사 준비를 논의했습니다.\n\n2. 주요 논의사항\n· 강당 사용\n· 책 나눔"
HEIGHTS = {390: 844, 1024: 768, 1280: 900, 1366: 768, 1440: 900}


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
        raw = req.post_data_json["messages"][0]["content"]
        state["requests"].append(raw)
        if state.get("expired"):
            route.fulfill(status=401, json={})
            return
        if state.get("hold"):
            state["pending"] = route
            return
        if "[초안]" in raw:
            answer = state["fact"]
        elif "다음은 사용자가 선택한 활동 기록 본문입니다" in raw:
            answer = state["draft"]
        elif "다음 회의 내용을 정리해 주세요" in raw:
            answer = state.get("summary", SUMMARY)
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
        if req.headers.get("content-type") == "application/octet-stream":
            state["uploads"] = state.get("uploads", 0) + 1
            if state.get("upload_error"):
                route.fulfill(status=503, json={})
            else:
                route.fulfill(json={"file": {"id": "picture1", "name": "garden.png"}})
            return
        saved = req.post_data_json
        state["saves"].append(saved)
        key = f"new-{len(state['saves'])}"
        name = state.get("stored_name", saved["name"]) if saved.get("doc_kind") else saved["name"]
        record = _record(saved.get("doc_kind"), key, name, created_at="2026-12-25T02:00:00Z")
        record.update(media_type=saved["media_type"], content_chars=len(saved["text"]))
        state["records"].append(record)
        state["contents"][key] = saved["text"]
        data = {"file": record}
    elif path == FILES:
        data = {"files": state["records"]}
    elif path.startswith(FILES + "/"):
        key = path.rsplit("/", 1)[1]
        if req.method == "DELETE" or key == "missing":
            state["failure"] = (req.method, key)
            route.fulfill(status=503, json={})
            return
        file = next(f for f in state["records"] if f["id"] == key)
        data = {"file": {**file, "content": state["contents"][key]}}
    route.fulfill(json=data)


@contextmanager
def _open(browser, width, records=(), height=None):
    ctx = browser.new_context(viewport={"width": width, "height": height or HEIGHTS[width]}, locale="ko-KR",
                              timezone_id="Asia/Seoul", reduced_motion="reduce")
    try:
        state = {
            "records": [
                _record("meeting", "m1", "행사 준비.txt", created_at="2026-12-01"),
                _record("meeting", "m2", "프로그램 회의.txt", created_at="2026-12-02"),
                *records,
            ],
            "contents": {"m1": "강당에서 행사를 엽니다.", "m2": "그림책 읽기와 도서 나눔을 준비합니다."},
            "requests": [], "saves": [], "draft": BODY + CHECKS, "fact": BODY + CHECKS + "\n\n고친 곳: 2",
        }
        ctx.set_default_timeout(6000)
        ctx.route("**/*", lambda route: _mock(route, state))
        ctx.add_init_script("localStorage.setItem('padiem-council-style', 'light')")
        page = ctx.new_page()
        state["dialogs"] = []
        state["errors"] = []
        page.on("pageerror", lambda err: state["errors"].append(str(err)))
        page.on("dialog", lambda d: (state["dialogs"].append(d.message), d.dismiss()))
        page.goto(BASE)
        page.locator("#councilAuthAction", has_text="내 계정").wait_for()
        page.wait_for_function("document.querySelectorAll('.council-book-check').length === 2")
        page.evaluate("document.fonts.ready")
        assert page.locator("html").get_attribute("data-style") == "light"
        yield page, state
        assert not state["errors"] and not state["dialogs"]
    finally:
        ctx.close()


def _tool(page, tool):
    page.locator(f'button.council-card-select[data-tool="{tool}"]').first.click()
    page.locator(f'html[data-active-tool="{tool}"] #councilBack').wait_for()


def _book_tab(page):
    # #10580: records, draft, checks and dates live in the 활동집 tab.
    if page.locator("#councilMeetingTabBook").get_attribute("aria-selected") != "true":
        page.locator("#councilMeetingTabBook").click()
        page.wait_for_function("() => document.querySelector('#councilMeetingTabBook').getAttribute('aria-selected') === 'true'")


def _notes_tab(page):
    if page.locator("#councilMeetingTabNotes").get_attribute("aria-selected") != "true":
        page.locator("#councilMeetingTabNotes").click()
        page.wait_for_function("() => document.querySelector('#councilMeetingTabNotes').getAttribute('aria-selected') === 'true'")


def _generate_book(page):
    _book_tab(page)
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


def _meeting(page):
    page.locator("#councilMeetingForm [name=title]").fill("겨울 독서 행사")
    page.locator("#councilMeetingForm [name=content]").fill("강당 사용과 책 나눔을 논의했습니다.")
    page.locator("#councilMeetingGenerate").click()
    page.wait_for_function("document.querySelector('#councilMeetingSave:not(:disabled)')")


def _selection(page):
    return page.locator(".council-book-check").evaluate_all("rows => rows.map(r => [r.value, r.checked])")


def _book_then_save_meeting(page):
    _tool(page, "meeting")
    _book_tab(page)
    page.get_by_role("button", name="프로그램 회의.txt 위로", exact=True).click()
    _generate_book(page)
    field = page.locator("#councilBookOutput")
    field.fill(field.input_value() + "\n\n직접 추가한 내용입니다.")
    # #10580 3: the date range folds under 기간으로 고르기.
    page.locator("#councilBookPeriodMore summary").click()
    page.locator("#councilBookStart").fill("2026-12-01")
    page.evaluate("window.initialBook = document.querySelector('#councilBookOutput')")
    original = _book_state(page)
    _notes_tab(page)
    _meeting(page)
    assert _selection(page) == [["m2", True], ["m1", True]]
    page.locator("#councilMeetingSave").click()
    page.locator(".council-archive-name", has_text="겨울 독서 행사").wait_for(state="attached")
    _book_tab(page)
    return original


@pytest.mark.parametrize("width", [390, 1280])
def test_meeting_save_preserves_edited_book_and_chapter_order(browser, width):
    with _open(browser, width) as (page, state):
        original = _book_then_save_meeting(page)
        assert "직접 추가" in original["body"] and original["height"] >= original["scroll"] - 2
        # #10641: 초안과 대조본의 본문이 같으므로 화면 숫자는 0곳이다.
        assert "강당 사용 시간 확인" in original["notes"]
        assert original["fact"] == "원문과 대조했습니다"
        assert _book_state(page) == original
        assert page.evaluate("window.initialBook === document.querySelector('#councilBookOutput')")
        assert page.locator("#councilBookStart").input_value() == "2026-12-01"
        assert _selection(page) == [["m2", True], ["m1", True], ["new-1", False]]
        assert page.locator("#councilBookSelectedCount").inner_text() == "2건 선택됨"
        assert len(state["saves"]) == 1
        page.locator("#councilBookGenerate").click()
        page.wait_for_function("!document.querySelector('#councilBookGenerate').disabled")
        prompt = state["requests"][-2]
        assert prompt.index("프로그램 회의.txt") < prompt.index("행사 준비.txt")
        assert "겨울 독서 행사.txt" not in prompt


MEETING_LINE = "소제목은 위 번호와 이름만 쓰고 #을 붙이지 마세요. 목록은 줄 앞에 ‘- ’ 대신 ‘· ’를 쓰세요."
POST_LINE = "제목부터 마지막 해시태그까지 그대로 게시할 내용만 쓰세요. 기호를 빼라는 말, 편집·게시 방법, 작성자에게 보내는 안내나 주석은 앞뒤 어디에도 넣지 마세요."
UNDATED_LINE = "행사 날짜가 없으므로 이미 열렸거나 앞으로 열릴 행사라고 단정하지 마세요. ‘열렸습니다’, ‘열릴 예정입니다’ 대신 시점을 정하지 않고 행사 내용만 소개하세요."
DATE_HINT = "날짜를 넣으면 글이 더 정확해집니다."
WAIT_HINT = "기록이 많으면 1~3분 걸릴 수 있습니다."


def _download(page, suffix):
    with page.expect_download(timeout=7000) as event:
        page.locator("#councilMeetingDownload" + suffix).click()
    download = event.value
    assert download.suggested_filename.endswith("." + (suffix.lower() or "txt"))
    return download.path().read_bytes()


def test_meeting_display_copy_text_save_and_prompt(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "meeting")
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        _meeting(page)
        page.locator("#councilMeetingCopy").click()
        page.locator("#councilMeetingCopy", has_text="복사됨").wait_for()
        copied = page.evaluate("navigator.clipboard.readText()")
        text = _download(page, "").decode("utf-8-sig")
        page.locator("#councilMeetingSave").click()
        # #10580: the saved record is drawn at once; it is read in the 활동집 tab.
        page.locator(".council-archive-name", has_text="겨울 독서 행사").wait_for(state="attached")
        assert page.locator("#councilMeetingOutput").input_value() == PLAIN
        assert copied.replace("\r\n", "\n") == text == state["saves"][0]["text"] == PLAIN
        assert MEETING_LINE in state["requests"][0]


@pytest.mark.parametrize("fmt", ["Hwpx", "Docx"])
def test_meeting_plain_numbered_headings_in_actual_document(browser, fmt):
    with _open(browser, 1280) as (page, state):
        _tool(page, "meeting")
        state["summary"] = SUMMARY + "\n\n### 추가 안건\n- 도서 대여"
        _meeting(page)
        # 편집한 현재 글을 쓰되 일반 번호 목록까지 소제목이 되지 않는다.
        field = page.locator("#councilMeetingOutput")
        assert field.input_value() == PLAIN + "\n\n추가 안건\n· 도서 대여"
        field.fill(field.input_value() + "\n1. 도서 대여 신청서 작성")
        with zipfile.ZipFile(io.BytesIO(_download(page, fmt))) as doc:
            assert doc.testzip() is None
            if fmt == "Hwpx":
                root = ElementTree.fromstring(doc.read("Contents/section0.xml"))
                heads = ["".join(r.itertext()) for r in root.findall('.//{*}run[@charPrIDRef="2"]')]
            else:
                root = ElementTree.fromstring(doc.read("word/document.xml"))
                heads = ["".join(p.itertext()) for p in root.findall(".//{*}p")
                         if any("Heading2" in s.attrib.values() for s in p.findall("./{*}pPr/{*}pStyle"))]
            assert heads == ["1. 회의 요약", "2. 주요 논의사항", "추가 안건"]
            assert "1. 도서 대여 신청서 작성" in "".join(root.itertext())


def _sns_form(page):
    page.locator("#councilSnsForm [name=event]").fill("겨울 독서 행사")
    page.locator("#councilSnsForm [name=content]").fill("주민과 그림책 읽기")
    return page.locator("#councilSnsForm [name=whenwhere]")


@pytest.mark.parametrize("platform", ["blog", "facebook", "instagram"])
@pytest.mark.parametrize("when", ["", "12월 28일 강당"])
def test_sns_prompt_with_and_without_date(browser, platform, when):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _sns_form(page).fill(when)
        page.locator(f'.council-sns-tab[data-platform="{platform}"]').click()
        page.locator("#councilSnsGenerate").click()
        page.locator("#councilSnsPreview").wait_for()
        prompt, = state["requests"]
        assert "입력한 내용에 없는 단체·사람 이름, 숫자, 날짜, 있었던 일을 지어내지 마세요. 모르는 것은 쓰지 말고 넘어가세요." in prompt
        assert ("입력한 날짜와 장소를 본문에 꼭 넣으세요." in prompt) == bool(when)
        assert (UNDATED_LINE in prompt) == (not when)
        assert POST_LINE in prompt


def test_date_hint_follows_input(browser):
    with _open(browser, 390) as (page, _):
        _tool(page, "sns")
        field = _sns_form(page)
        hint = page.get_by_text(DATE_HINT, exact=True)
        assert hint.is_visible() and field.get_attribute("aria-describedby") == hint.get_attribute("id")
        field.fill("12월 28일 강당")
        assert not hint.is_visible()
        field.fill("  ")
        assert hint.is_visible()


@pytest.mark.parametrize("width,height", [(1024, 768), (1280, 720), (1366, 768), (1440, 900)])
def test_search_message_after_enter(browser, width, height):
    with _open(browser, width, height=height) as (page, _):
        box = page.locator("#councilSearch")
        box.fill("안내지도")
        box.press("Enter")
        status = page.locator("#councilSearchStatus")
        status.wait_for()
        page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        pos = status.evaluate("""el => {
            const {left, right, top, bottom} = el.getBoundingClientRect();
            const hit = document.elementFromPoint((left + right) / 2, (top + bottom) / 2);
            return {left, right, top, bottom, hit: el.contains(hit), scroll: window.scrollY};
        }""")
        assert "일치하는 업무 도구가 없습니다" in status.inner_text()
        assert 0 <= pos["top"] < pos["bottom"] <= height and pos["hit"], pos
        assert 0 <= pos["left"] < pos["right"] <= width and pos["scroll"] > 0, pos
        assert box.get_attribute("placeholder") == "도구 찾기 (예: 축사, 회의)"
        box.fill("회의록")
        box.press("Enter")
        assert status.is_hidden()


@pytest.mark.parametrize("tool,terms", [
    ("meeting", ["회의록", "의정보고서", "회의", "활동집", "요약"]),
    ("speech", ["연설", "축사", "인사말"]),
    ("sns", ["보도자료", "SNS", "블로그", "인스타", "홍보", "사진"]),
])
def test_find_tool_by_alias_and_existing_words(browser, tool, terms):
    # 다른 도구의 저장 목록에 같은 낱말이 있어도 명시한 검색어가 우선한다.
    records = [_record("speech", "s1", "회의록 의정보고서 보도자료.txt"), _record("sns", "s2", "연설 연설.txt")]
    with _open(browser, 1366, records) as (page, _):
        page.locator("#council-speech .council-saved-open").first.wait_for(state="attached")
        page.locator("#council-sns .council-saved-open").first.wait_for(state="attached")
        for term in terms:
            box = page.locator("#councilSearch")
            box.fill(term)
            box.press("Enter")
            assert page.locator("html").get_attribute("data-active-tool") == tool, term
            assert page.locator("#councilSearchStatus").is_hidden()
            page.locator("#councilBack").click()


@pytest.mark.parametrize("tool", ["Speech", "Sns", "Meeting", "Book"])
def test_save_status_keeps_actual_name_after_button_resets(browser, tool):
    with _open(browser, 390) as (page, state):
        _tool(page, "meeting" if tool == "Book" else tool.lower())
        if tool == "Book":
            _generate_book(page)
        elif tool == "Meeting":
            _meeting(page)
        else:
            if tool == "Speech":
                page.locator("#councilSpeechForm [name=event]").fill("겨울 독서 행사")
            else:
                _sns_form(page)
            page.locator(f"#council{tool}Generate").click()
            page.locator(f"#council{tool}Result").wait_for()
        state["stored_name"] = "겨울 독서 행사 (2).txt"
        button = page.locator(f"#council{tool}Save")
        button.click()
        button.filter(has_text="저장됨").wait_for()
        button.filter(has_text="내 기록에 저장").wait_for()
        line = page.get_by_role("status").filter(has_text="내 기록에 저장했습니다 —")
        assert line.count() == 1 and line.is_visible()
        if tool == "Meeting":
            # #10580 4: the saved meeting notice also offers '활동집 만들기'.
            assert line.inner_text().startswith("내 기록에 저장했습니다 — 겨울 독서 행사 (2)")
            assert page.locator("#councilMeetingBookGo").inner_text().strip() == "활동집 만들기"
        else:
            assert line.inner_text() == "내 기록에 저장했습니다 — 겨울 독서 행사 (2)"
        _in_view(line)


def _in_view(line):
    bounds = line.evaluate("el => el.getBoundingClientRect().toJSON()")
    assert 0 <= bounds["top"] < bounds["bottom"] <= HEIGHTS[390], bounds
    assert 0 <= bounds["left"] < bounds["right"] <= 390, bounds


def _photo(page):
    data = page.evaluate("Array.from(atob(document.createElement('canvas').toDataURL().split(',')[1]), c => c.charCodeAt(0))")
    page.locator("#councilSnsPhotoInput").set_input_files(
        {"name": "garden.png", "mimeType": "image/png", "buffer": bytes(data)}
    )


@pytest.mark.parametrize("action,expected", [
    ("upload", "사진 저장 실패: garden.png"),
    ("delete", "사진 삭제 실패: garden.png"),
    ("open", "저장된 활동집의 본문을 읽을 수 없습니다."),
])
def test_read_and_photo_failures_are_inline(browser, action, expected):
    with _open(browser, 390, [_record("book", "missing", "활동집 - 지난 활동집.txt")]) as (page, state):
        original = None
        if action == "open":
            _tool(page, "meeting")
            _generate_book(page)
            original = _book_state(page)
            page.locator(".council-book-open").click()
        else:
            _tool(page, "sns")
            state["upload_error"] = action == "upload"
            _photo(page)
            if action == "delete":
                page.locator(".council-photo-remove").click()
                page.locator(".council-photo-confirm-yes").click()
        line = page.get_by_role("status").filter(has_text=expected)
        for _ in range(100):
            if state["dialogs"] or line.is_visible():
                break
            page.wait_for_timeout(40)
        assert not state["dialogs"] and line.is_visible()
        assert line.inner_text() == expected
        _in_view(line)
        if action == "open":
            assert state["failure"] == ("GET", "missing") and _book_state(page) == original
        else:
            assert state["uploads"] == 1
            assert page.locator(".council-photo-item").count() == int(action == "delete")
            if action == "delete":
                assert state["failure"] == ("DELETE", "picture1")


def test_no_native_alerts():
    assert not re.search(r"\balert\s*\(", (STATIC / "council-app.js").read_text(encoding="utf-8"))


def _begin_book(page, state):
    _tool(page, "meeting")
    _book_tab(page)
    page.locator(".council-book-check").first.check()
    state["hold"] = True
    with page.expect_request("**/api/chat/stream"):
        page.locator("#councilBookGenerate").click()
    page.wait_for_timeout(1100)


def _finish_book(page, state, success):
    state["hold"] = False
    route = state.pop("pending")
    if success:
        route.fulfill(content_type="text/event-stream", body='data: {"delta":"활동집"}\n\nevent: done\ndata: {}\n\n')
    else:
        route.fulfill(status=503, json={})
    page.wait_for_function("!document.querySelector('#councilBookGenerate').disabled")


@pytest.mark.parametrize("success", [True, False])
def test_book_estimate_is_visible_only_while_busy(browser, success):
    with _open(browser, 390) as (page, state):
        _begin_book(page, state)
        hint = page.get_by_text(WAIT_HINT, exact=True)
        button = page.locator("#councilBookGenerate")
        visible, label = hint.is_visible(), button.inner_text()
        _finish_book(page, state, success)
        assert visible and re.search(r"생성 중… [1-9]\d*초", label)
        assert not hint.is_visible() and button.inner_text() == "선택 기록으로 활동집 초안 생성"
        assert page.locator("#councilBookNotice").get_attribute("data-tone") == ("success" if success else "error")


def test_login_expiry_keeps_input_and_explains_return(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "meeting")
        state["expired"] = True
        page.locator("#councilMeetingForm [name=title]").fill("겨울 독서 행사")
        field = page.locator("#councilMeetingForm [name=content]")
        field.fill("기록을 보존합니다.")
        page.locator("#councilMeetingGenerate").click()
        page.locator("#councilAuthPanel").wait_for()
        assert page.locator("#councilAuthStatus").inner_text() == "로그인이 풀렸습니다. 다시 로그인하면 이 화면에서 이어 갑니다."
        assert field.input_value() == "기록을 보존합니다."
