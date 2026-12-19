"""#261220 A2UI card export: table CSV, copy feedback, TXT and saved answers.

The table card gets the same CSV download as a normal table and says 복사됨
after copying. TXT download, saved-answer title/content and the saved-answer
dialog turn a fenced a2ui block into readable text (table rows / card content)
and never leave the fenced JSON in the owner-visible result.
"""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import pytest

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

requires_browser = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

HERE = Path(__file__).resolve().parent
SITE = HERE.parent / "static"
WAIT_MS = 10000
CONVERSATION_ID = "conv_a2ui_export"
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "시험 사용자", "email": "tester@example.com"},
    "history_ready": True, "project_files_ready": True,
    "shared_login_enabled": True, "shared_session_present": True,
}


def table_card():
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "table_card",
            "catalogId": "padiem-chat-v1",
            "components": [
                {"id": "root", "component": "Card", "child": "box"},
                {"id": "box", "component": "Column", "children": ["cmp_table", "actions"]},
                {"id": "cmp_table", "component": "Table",
                 "columns": ["항목", "1월", "2월"],
                 "rows": [["음악 스트리밍", "10,900", "10,900"],
                          ["최종합계", "74,400", "74,400"]]},
                {"id": "actions", "component": "Row", "children": ["copy_button"], "justify": "end"},
                {"id": "copy_label", "component": "Text", "text": "복사"},
                {"id": "copy_button", "component": "Button", "child": "copy_label",
                 "action": {"functionCall": {"@call": "copyText", "args": {"target": "cmp_table"}}}},
            ],
            "dataModel": {},
        },
    }]


def mail_card():
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "mail_card",
            "catalogId": "padiem-chat-v1",
            "components": [
                {"id": "root", "component": "Card", "child": "mail"},
                {"id": "mail", "component": "Column",
                 "children": ["to_row", "subject_row", "body", "actions"]},
                {"id": "to_row", "component": "Row", "children": ["to_label", "to_value"]},
                {"id": "to_label", "component": "Text", "text": "받는 사람", "variant": "caption"},
                {"id": "to_value", "component": "Text", "text": {"@path": "/mail/to"}},
                {"id": "subject_row", "component": "Row", "children": ["subject_label", "subject_value"]},
                {"id": "subject_label", "component": "Text", "text": "제목", "variant": "caption"},
                {"id": "subject_value", "component": "Text", "text": {"@path": "/mail/subject"}},
                {"id": "body", "component": "Text", "text": {"@path": "/mail/body"}},
                {"id": "actions", "component": "Row", "children": ["copy_button"], "justify": "end"},
                {"id": "copy_label", "component": "Text", "text": "복사"},
                {"id": "copy_button", "component": "Button", "child": "copy_label",
                 "action": {"functionCall": {"@call": "copyText", "args": {"target": "mail"}}}},
            ],
            "dataModel": {"mail": {
                "to": "김민수 팀장님",
                "subject": "회의 일정 변경",
                "body": "회의를 금요일 오전 10시로 옮기려고 합니다.",
            }},
        },
    }]


def fenced(messages):
    return "```a2ui\n" + json.dumps(messages, ensure_ascii=False) + "\n```"


def _stream(answer: str) -> bytes:
    frames = [("meta", {"stream": True}), ("delta", {"delta": answer}),
              ("done", {"done": True, "turn_status": "complete", "conversation_id": CONVERSATION_ID})]
    return "".join(f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                   for event, data in frames).encode("utf-8")


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def base():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{web.server_address[1]}"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


@pytest.fixture(autouse=True)
def _close_contexts_after_each_test(browser):
    yield
    for context in list(browser.contexts):
        context.close()


def _outputs_route(handler, state):
    url = handler.request.url
    path = url.split("?")[0]
    method = handler.request.method
    if path.endswith("/api/outputs") and method == "GET":
        handler.fulfill(status=200, content_type="application/json",
                        body=json.dumps({"outputs": state["list"], "next_cursor": None}))
        return True
    if path.endswith("/api/outputs") and method == "POST":
        body = json.loads(handler.request.post_data or "{}")
        state["saved"].append(body)
        record = {
            "id": "out_" + "a" * 32,
            "title": body.get("title", ""),
            "content": body.get("content", ""),
            "conversation_id": None,
            "project_id": None,
        }
        state["details"][record["id"]] = record
        state["list"].append({"id": record["id"], "title": record["title"]})
        handler.fulfill(status=200, content_type="application/json",
                        body=json.dumps({"ok": True, "output": record}))
        return True
    prefix = path.split("/api/outputs/", 1)
    if len(prefix) == 2 and method == "GET":
        record = state["details"].get(prefix[1])
        if record is not None:
            handler.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True, "output": record}))
            return True
    return False


def _open_chat(browser, base, answer, outputs_state=None):
    state = outputs_state if outputs_state is not None else {"list": [], "details": {}, "saved": []}
    context = browser.new_context(viewport={"width": 1440, "height": 950}, accept_downloads=True)
    context.set_default_timeout(WAIT_MS)

    def route(handler):
        url = handler.request.url
        path = url.split("?")[0]
        if path.endswith("/api/chat/stream"):
            handler.fulfill(status=200, content_type="text/event-stream", body=_stream(answer))
        elif path.endswith("/api/auth/status"):
            handler.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))
        elif path.endswith("/api/conversations"):
            handler.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True, "conversations": [], "has_more": False}))
        elif "/api/projects" in url:
            handler.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True, "projects": [], "has_more": False}))
        elif "/api/outputs" in url and _outputs_route(handler, state):
            pass
        elif "/api/" in url:
            handler.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))
        else:
            handler.continue_()

    context.route("**/*", route)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"{base}/")
    page.wait_for_selector("#messageInput")
    page.wait_for_timeout(1000)
    if answer is not None:
        page.locator("#messageInput").fill("표로 정리해 줘")
        page.locator("#sendButton").click()
        page.wait_for_selector('.assistant-message[data-rich-response="true"]')
    page.errors = errors
    return page, state


def _wait_until(page, predicate, attempts=60):
    for _ in range(attempts):
        if predicate():
            return True
        page.wait_for_timeout(100)
    return False


@requires_browser
def test_table_card_has_csv_download_and_copy_feedback(browser, base):
    page, _state = _open_chat(browser, base, fenced(table_card()))
    page.wait_for_selector(".a2ui-surface .a2ui-table")
    csv_button = page.locator(".a2ui-surface .rich-table-download")
    copy_button = page.locator(".a2ui-surface .a2ui-button")
    assert csv_button.count() == 1 and csv_button.inner_text() == "CSV 다운로드"
    assert copy_button.count() == 1 and copy_button.inner_text() == "복사"

    page.evaluate("window.PadiemAnswerCopy = { copyText: (text) => { window.__copied = text; return true; } }")
    copy_button.click()
    page.wait_for_function("document.querySelector('.a2ui-surface .a2ui-button').textContent === '복사됨'")
    copied = page.evaluate("window.__copied")
    assert "항목 | 1월 | 2월" in copied
    assert "음악 스트리밍 | 10,900 | 10,900" in copied

    with page.expect_download() as download_info:
        csv_button.click()
    download = download_info.value
    assert download.suggested_filename == "padiem-table-01.csv"
    raw = Path(download.path()).read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    assert '"항목","1월","2월"' in text
    assert '"음악 스트리밍","10,900","10,900"' in text
    assert "```a2ui" not in text and "createSurface" not in text
    assert page.errors == []


@requires_browser
def test_table_csv_button_hands_the_same_rows_to_the_downloader(browser, base):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.set_default_timeout(WAIT_MS)
    context.route("**/a2ui-blank.html", lambda route: route.fulfill(
        status=200, content_type="text/html; charset=utf-8",
        body='<!doctype html><html lang="ko"><head><meta charset="utf-8">'
             '<link rel="stylesheet" href="./a2ui-surface.css"></head>'
             '<body><div id="host"></div><script src="./a2ui-renderer.js"></script></body></html>'))
    page = context.new_page()
    page.goto(f"{base}/a2ui-blank.html")
    page.wait_for_function("window.PadiemA2ui !== undefined")
    result = page.evaluate("""(messages) => {
      const host = document.getElementById("host");
      window.__downloaded = [];
      const result = PadiemA2ui.render(host, messages, {
        strict: true,
        copyText: () => true,
        downloadCsv: (rows, index) => { window.__downloaded.push({ rows, index }); },
      });
      return { ok: result.ok, errors: result.errors.map((item) => item.code),
               buttons: Array.from(host.querySelectorAll("button")).map((node) => node.textContent) };
    }""", table_card())
    assert result == {"ok": True, "errors": [], "buttons": ["CSV 다운로드", "복사"]}
    page.locator("#host .rich-table-download").click()
    assert page.evaluate("window.__downloaded") == [{
        "rows": [
            ["항목", "1월", "2월"],
            ["음악 스트리밍", "10,900", "10,900"],
            ["최종합계", "74,400", "74,400"],
        ],
        "index": 0,
    }]


@requires_browser
def test_answer_txt_download_humanizes_a2ui_card_and_filename(browser, base):
    page, _state = _open_chat(browser, base, fenced(table_card()))
    page.wait_for_selector(".answer-actions .answer-more")
    page.locator(".answer-actions .answer-more").click()
    with page.expect_download() as download_info:
        page.locator(".answer-actions .answer-download").click()
    download = download_info.value
    name = download.suggested_filename
    assert name.endswith(".txt")
    assert "```" not in name and "a2ui" not in name
    assert "항목" in name
    text = Path(download.path()).read_text(encoding="utf-8")
    assert "항목 | 1월 | 2월" in text
    assert "음악 스트리밍 | 10,900 | 10,900" in text
    assert "```a2ui" not in text and "createSurface" not in text
    assert page.errors == []


@requires_browser
def test_saved_answer_title_and_content_humanize_a2ui_cards(browser, base):
    answer = fenced(table_card()) + "\n\n" + fenced(mail_card())
    page, state = _open_chat(browser, base, answer)
    page.wait_for_selector(".a2ui-surface .a2ui-table")
    page.wait_for_selector(".answer-actions .answer-save", state="attached")
    page.wait_for_function(
        "(() => { const b = document.querySelector('.answer-actions .answer-save'); return b && !b.hidden && !b.disabled; })()")
    page.locator(".answer-actions .answer-more").click()
    page.locator(".answer-actions .answer-save").click()
    assert _wait_until(page, lambda: len(state["saved"]) == 1)
    saved = state["saved"][0]
    assert saved["title"].startswith("항목 | 1월 | 2월")
    assert "```a2ui" not in saved["title"]
    for expected in ("항목 | 1월 | 2월", "음악 스트리밍 | 10,900 | 10,900",
                     "받는 사람: 김민수 팀장님", "제목: 회의 일정 변경",
                     "회의를 금요일 오전 10시로 옮기려고 합니다."):
        assert expected in saved["content"]
    assert "```a2ui" not in saved["content"] and "createSurface" not in saved["content"]

    page.wait_for_function("document.querySelectorAll('#librarySavedList button').length === 1")
    assert page.locator("#librarySavedList button").inner_text() == saved["title"]
    page.evaluate("document.querySelector('#librarySavedList button').click()")
    page.wait_for_selector("#savedOutputDialog[open]")
    assert page.locator("#savedOutputTitleInput").input_value() == saved["title"]
    content = page.locator("#savedOutputContent").inner_text()
    assert "항목 | 1월 | 2월" in content
    assert "받는 사람: 김민수 팀장님" in content
    assert "```a2ui" not in content and "createSurface" not in content
    assert page.errors == []


@requires_browser
def test_legacy_saved_answer_with_raw_a2ui_is_shown_as_readable_text(browser, base):
    raw = fenced(table_card())
    state = {
        "list": [{"id": "out_" + "b" * 32, "title": "```a2ui"}],
        "details": {"out_" + "b" * 32: {
            "id": "out_" + "b" * 32, "title": "```a2ui", "content": raw,
            "conversation_id": None, "project_id": None,
        }},
        "saved": [],
    }
    page, _state = _open_chat(browser, base, None, outputs_state=state)
    page.wait_for_function("document.querySelectorAll('#librarySavedList button').length === 1")
    assert "```a2ui" not in page.locator("#librarySavedList").inner_text()
    page.evaluate("document.querySelector('#librarySavedList button').click()")
    page.wait_for_selector("#savedOutputDialog[open]")
    title = page.locator("#savedOutputTitleInput").input_value()
    assert title.startswith("항목 | 1월 | 2월") and "```a2ui" not in title
    content = page.locator("#savedOutputContent").inner_text()
    assert "항목 | 1월 | 2월" in content and "음악 스트리밍 | 10,900 | 10,900" in content
    assert "```a2ui" not in content and "createSurface" not in content
    assert page.errors == []
