"""#9932 browser: schedule-card check cells with an item id toggle completion.

The mount script (a2ui-chat-mount.js) enhances schedule tables after the
A2UI renderer draws them. Calendar API calls are stubbed at the browser
edge; the stub owns the persisted completed state per test.
"""
from __future__ import annotations

import html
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
HEADERS = ["완료", "날짜", "시간", "제목"]


def schedule_surface(rows):
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "schedule_card",
            "catalogId": "padiem-chat-v1",
            "components": [
                {"id": "root", "component": "Card", "child": "box"},
                {"id": "box", "component": "Column", "children": ["schedule_table"]},
                {"id": "schedule_table", "component": "Table",
                 "columns": HEADERS, "rows": rows},
            ],
            "dataModel": {},
        },
    }]


def page_html(rows):
    payload = html.escape(json.dumps(schedule_surface(rows), ensure_ascii=False))
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<link rel="stylesheet" href="./a2ui-surface.css"></head><body>'
        '<div id="messageList"><article class="assistant-message">'
        '<div class="assistant-content"><div class="rich-response">'
        f'<div class="rich-code-block"><code data-language="a2ui">{payload}</code></div>'
        "</div></div></article></div>"
        '<script src="./a2ui-renderer.js"></script>'
        '<script src="./a2ui-chat-mount.js"></script>'
        "</body></html>"
    )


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


def _open(browser, base, rows, *, completed=False, readable=True):
    """Open a page whose only message is one schedule card.

    The stub calendar API keeps one persisted completed flag; `readable`
    False makes the detail read answer 404 (someone else's item).
    """
    state = {"completed": completed, "posts": []}
    context = browser.new_context(viewport={"width": 800, "height": 600})
    context.set_default_timeout(WAIT_MS)

    def fulfill(route, body, status=200):
        route.fulfill(status=status, content_type="application/json",
                      body=json.dumps(body, ensure_ascii=False))

    def api(route):
        request = route.request
        url = request.url
        if "/completion" in url:
            payload = json.loads(request.post_data or "{}")
            state["posts"].append((request.method, url, payload))
            state["completed"] = bool(payload.get("completed"))
            stamp = "2026-12-16T00:00:00Z" if state["completed"] else None
            fulfill(route, {"ok": True, "appointment": {"completed_at": stamp}})
        elif "/api/calendar/items/" in url:
            if not readable:
                fulfill(route, {"ok": False}, status=404)
            else:
                stamp = "2026-12-15T00:00:00Z" if state["completed"] else None
                fulfill(route, {"ok": True, "detail": {"item": {"completed_at": stamp}}})
        else:
            route.fulfill(status=404, body="{}")

    context.route("**/api/calendar/**", api)
    context.route("**/schedule-9932.html", lambda route: route.fulfill(
        status=200, content_type="text/html; charset=utf-8", body=page_html(rows)))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"{base}/schedule-9932.html")
    page.wait_for_selector(".a2ui-table")
    page.errors = errors
    return page, state


def _check(page):
    return page.locator(".a2ui-schedule-check").first


@requires_browser
def test_click_toggles_and_persists(browser, base):
    page, state = _open(browser, base, [["☐appointment:apt_1", "2026-12-15", "09:00", "회의 준비"]])
    button = _check(page)
    button.wait_for()
    assert button.get_attribute("role") == "checkbox"
    assert button.get_attribute("aria-checked") == "false"
    assert button.inner_text() == "☐"
    assert "apt_1" not in button.inner_text()

    button.click()
    page.wait_for_function(
        "document.querySelector('.a2ui-schedule-check').getAttribute('aria-checked') === 'true'")
    assert state["posts"] == [(
        "POST",
        state["posts"][0][1],
        {"completed": True},
    )]
    assert state["posts"][0][1].endswith("/api/calendar/appointments/apt_1/completion")
    assert button.inner_text() == "☑"
    assert page.errors == []
    page.context.close()


@requires_browser
def test_keyboard_space_toggles(browser, base):
    page, state = _open(browser, base, [["☐work_log:log_9", "2026-12-15", "", "기록"]])
    button = _check(page)
    button.wait_for()
    button.focus()
    page.keyboard.press("Space")
    page.wait_for_function(
        "document.querySelector('.a2ui-schedule-check').getAttribute('aria-checked') === 'true'")
    assert state["posts"][0][2] == {"completed": True}
    assert state["posts"][0][1].endswith("/api/calendar/work-logs/log_9/completion")
    page.context.close()


@requires_browser
def test_stored_completed_state_shows_on_load(browser, base):
    page, _state = _open(
        browser, base,
        [["☐appointment:apt_2", "2026-12-15", "", "자료 확인"]],
        completed=True,
    )
    button = _check(page)
    button.wait_for()
    page.wait_for_function(
        "document.querySelector('.a2ui-schedule-check').getAttribute('aria-checked') === 'true'")
    assert button.inner_text() == "☑"
    page.context.close()


@requires_browser
def test_unreadable_item_stays_static_text(browser, base):
    page, state = _open(
        browser, base,
        [["☑appointment:apt_3", "2026-12-15", "", "남의 일정"]],
        readable=False,
    )
    page.wait_for_selector(".a2ui-table tbody td span")
    assert page.locator(".a2ui-schedule-check").count() == 0
    assert page.locator(".a2ui-table tbody td").first.inner_text() == "☑"
    assert state["posts"] == []
    page.context.close()


@requires_browser
def test_old_card_without_id_stays_plain_text(browser, base):
    page, state = _open(browser, base, [["☐", "2026-12-15", "", "회의 준비"]])
    page.wait_for_selector(".a2ui-table tbody td")
    assert page.locator(".a2ui-schedule-check").count() == 0
    assert page.locator(".a2ui-table tbody td").first.inner_text() == "☐"
    assert state["posts"] == []
    page.context.close()
