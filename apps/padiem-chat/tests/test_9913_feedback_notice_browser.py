"""#9913: a real unread-feedback notice must not block chat controls."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright
except ImportError:
    PlaywrightTimeoutError = TimeoutError
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
ORIGIN = "http://feedback-notice.invalid"


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright unavailable")
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


@pytest.fixture
def open_notice(browser):
    pages = []

    def open_page(width, height=900, feedback=None):
        if feedback is None:
            feedback = {"unread_fixed_count": 1}
        page = browser.new_page(viewport={"width": width, "height": height},
                                locale="ko-KR", reduced_motion="reduce")
        pages.append(page)

        def route_request(route):
            url = urlsplit(route.request.url)
            if url.netloc != "feedback-notice.invalid" or route.request.resource_type == "media":
                return route.abort()
            if url.path == "/api/auth/status":
                return route.fulfill(json={
                    "ready": True, "authenticated": True,
                    "user": {"email": "qa@padiem.local", "name": "QA"},
                    "session_state": "active", "shared_login_enabled": False,
                    "shared_session_present": False, "status_reachable": True,
                    "history_ready": True, "project_files_ready": True,
                    "model_requires_session": False,
                })
            if url.path == "/api/chat/feedback" and route.request.method == "GET":
                return route.fulfill(json={"ok": True, "feedback": [], **feedback})
            if url.path.startswith("/api/"):
                return route.fulfill(status=404, json={"ok": False})
            asset = STATIC / url.path.lstrip("/")
            if asset.is_file():
                return route.fulfill(path=asset)
            return route.abort()

        page.route("**/*", route_request)
        page.goto(f"{ORIGIN}/index.html?theme=light", wait_until="domcontentloaded")
        page.locator("#feedbackNotice").wait_for(state="visible", timeout=15000)
        page.evaluate("document.fonts.ready")
        return page

    yield open_page
    for page in pages:
        page.close()


def screenshot(page, width):
    # Evidence is opt-in and stays outside the worktree; use different stages.
    directory = os.environ.get("NOTICE_9913_SCREENSHOT_DIR")
    stage = os.environ.get("NOTICE_9913_STAGE")
    if directory and stage:
        page.screenshot(path=Path(directory) / f"{stage}-{width}.png", animations="disabled")


@pytest.mark.parametrize("width", [1440, 1024])
def test_visible_notice_does_not_block_real_wide_toggle(open_notice, width):
    page = open_notice(width)
    # Enter the chat state in the same way as the existing wide-view harness;
    # do not replace the notice, toggle, their styling, or their handlers.
    page.locator(".app-shell").evaluate("el => el.dataset.state = 'chat'")
    toggle = page.locator("#chatWideToggle")
    toggle.wait_for(state="visible")
    notice = page.locator("#feedbackNotice")
    assert notice.is_visible()
    screenshot(page, width)
    n, t = notice.bounding_box(), toggle.bounding_box()
    assert n and t
    greeting_rects = page.locator("#emptyState h1").evaluate("""heading => {
        const walker = document.createTreeWalker(heading, NodeFilter.SHOW_TEXT);
        const rects = [];
        while (walker.nextNode()) {
            const range = document.createRange();
            range.selectNodeContents(walker.currentNode);
            for (const rect of range.getClientRects())
                if (rect.width && rect.height) rects.push(rect.toJSON());
        }
        return rects;
    }""")
    assert greeting_rects
    for rect in greeting_rects:
        assert (n["x"] + n["width"] <= rect["left"] or rect["right"] <= n["x"] or
                n["y"] + n["height"] <= rect["top"] or rect["bottom"] <= n["y"]), (n, rect)
    overlap_w = min(n["x"] + n["width"], t["x"] + t["width"]) - max(n["x"], t["x"])
    overlap_h = min(n["y"] + n["height"], t["y"] + t["height"]) - max(n["y"], t["y"])
    click_error = None
    try:
        toggle.click(timeout=2500)  # trusted Playwright pointer input, never force/JS click
    except PlaywrightTimeoutError as exc:
        click_error = str(exc)
    assert overlap_w < 0 or overlap_h < 0, (
        f"notice overlaps wide toggle: notice={n}, toggle={t}; click_error={click_error}"
    )
    assert click_error is None, click_error
    assert toggle.get_attribute("aria-pressed") == "true"
    assert notice.is_visible()


@pytest.mark.parametrize("width", [1440, 1024, 390])
def test_notice_has_accessible_close_and_dismisses(open_notice, width):
    page = open_notice(width, 844 if width == 390 else 900)
    notice = page.locator("#feedbackNotice")
    close = notice.locator("button").filter(has_text="×")
    assert close.count() == 1, "notice needs one visible accessible × close button"
    assert close.is_visible()
    assert close.get_attribute("aria-label") == "닫기"
    page.evaluate("window.__padiemLocale.apply('en')")
    assert close.get_attribute("aria-label") == "Close"
    writes = []
    page.on("request", lambda request: writes.append(request.url) if request.method != "GET" else None)
    name = close.get_attribute("aria-label")
    assert name and name.strip(), "the × button needs an accessible label"
    notice.get_by_role("button", name=name, exact=True).click()
    assert notice.is_hidden()
    page.evaluate("window.__padiemLocale.apply('ko')")
    assert notice.is_hidden()
    assert not any("/api/chat/feedback" in url for url in writes)


def test_390_notice_stays_in_flow_above_greeting(open_notice):
    page = open_notice(390, 844)
    notice = page.locator("#feedbackNotice")
    greeting = page.locator("#emptyState h1")
    greeting.wait_for(state="visible")
    screenshot(page, 390)
    assert notice.evaluate("el => getComputedStyle(el).position") == "static"
    n, g = notice.bounding_box(), greeting.bounding_box()
    assert n and g
    assert g["y"] - (n["y"] + n["height"]) >= 8, (n, g)
    assert n["x"] >= 0 and n["x"] + n["width"] <= 390


def fixed_item(letter):
    return {"id": "fb_" + letter * 32, "body": "sample", "status": "fixed",
            "fixed_version": 1, "unread_fixed": True, "replies": [],
            "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}


def test_dismissal_preserves_unread_and_new_feedback_reappears(open_notice):
    feedback = {"unread_fixed_count": 1, "feedback": [fixed_item("a")]}
    page = open_notice(1440, feedback=feedback)
    notice = page.locator("#feedbackNotice")
    requests = []
    page.on("request", lambda request: requests.append((request.method, request.url)))
    notice.locator("#feedbackNoticeClose").click()
    assert notice.is_hidden()

    def refresh_and_close():
        page.locator("#feedbackButton").click()
        with page.expect_response(lambda response: response.url.endswith("/api/chat/feedback")
                                  and response.request.method == "GET"):
            page.locator("#feedbackOwnTab").click()
        page.locator("#feedbackClose").click()

    refresh_and_close()
    assert notice.is_hidden()
    assert feedback["unread_fixed_count"] == 1
    assert not any(method != "GET" and "/api/chat/feedback" in url for method, url in requests)

    feedback["unread_fixed_count"] = 2
    feedback["feedback"].append(fixed_item("b"))
    refresh_and_close()
    notice.wait_for(state="visible", timeout=3000)


def test_replaced_unread_item_reappears_even_when_count_is_unchanged(open_notice):
    feedback = {"unread_fixed_count": 1, "feedback": [fixed_item("a")]}
    page = open_notice(1440, feedback=feedback)
    notice = page.locator("#feedbackNotice")
    page.locator("#feedbackNoticeClose").click()
    assert notice.is_hidden()
    feedback["feedback"] = [fixed_item("b")]
    page.locator("#feedbackButton").click()
    with page.expect_response(lambda response: response.url.endswith("/api/chat/feedback")
                              and response.request.method == "GET"):
        page.locator("#feedbackOwnTab").click()
    page.locator("#feedbackClose").click()
    notice.wait_for(state="visible", timeout=3000)


def test_reply_notice_can_be_dismissed_without_acknowledgement(open_notice):
    item = fixed_item("a")
    item.update(status="new", unread_fixed=False, unread_ops_replies=1, replies=[{
        "id": "reply-one", "side": "ops", "body": "reply", "created_at": "2026-01-01T00:00:00Z",
    }])
    feedback = {"unread_fixed_count": 0, "unread_ops_replies_count": 1, "feedback": [item]}
    page = open_notice(1440, feedback=feedback)
    notice = page.locator("#feedbackNotice")
    assert "답글" in notice.locator("#feedbackNoticeText").inner_text()
    requests = []
    page.on("request", lambda request: requests.append((request.method, request.url)))
    notice.locator("#feedbackNoticeClose").click()
    assert notice.is_hidden()
    assert not any("/api/chat/feedback" in url for _, url in requests)


def test_incomplete_unread_page_stays_dismissed_until_count_increases(open_notice):
    feedback = {"unread_fixed_count": 2, "feedback": [fixed_item("a")],
                "next_cursor": "fb_" + "a" * 32}
    page = open_notice(1440, feedback=feedback)
    notice = page.locator("#feedbackNotice")
    notice.locator("#feedbackNoticeClose").click()
    assert notice.is_hidden()

    def refresh_and_close():
        page.locator("#feedbackButton").click()
        with page.expect_response(lambda response: response.url.endswith("/api/chat/feedback")
                                  and response.request.method == "GET"):
            page.locator("#feedbackOwnTab").click()
        page.locator("#feedbackClose").click()

    refresh_and_close()
    assert notice.is_hidden()
    feedback["unread_fixed_count"] = 3
    refresh_and_close()
    notice.wait_for(state="visible", timeout=3000)


def test_reply_read_after_dismissal_does_not_restore_unchanged_fixed_notice(open_notice):
    item = fixed_item("a")
    item.update(unread_ops_replies=1, replies=[{
        "id": "reply-one", "side": "ops", "body": "reply", "created_at": "2026-01-01T00:00:00Z",
    }])
    feedback = {"unread_fixed_count": 1, "unread_ops_replies_count": 1, "feedback": [item]}
    page = open_notice(1440, feedback=feedback)
    notice = page.locator("#feedbackNotice")
    notice.locator("#feedbackNoticeClose").click()
    assert notice.is_hidden()
    feedback["unread_ops_replies_count"] = 0
    item["unread_ops_replies"] = 0
    page.locator("#feedbackButton").click()
    with page.expect_response(lambda response: response.url.endswith("/api/chat/feedback")
                              and response.request.method == "GET"):
        page.locator("#feedbackOwnTab").click()
    page.locator("#feedbackClose").click()
    assert notice.is_hidden()


def test_reply_count_falling_after_partial_read_does_not_restore_notice(open_notice):
    item = fixed_item("a")
    item.update(unread_ops_replies=1, replies=[{
        "id": "reply-one", "side": "ops", "body": "reply", "created_at": "2026-01-01T00:00:00Z",
    }])
    feedback = {"unread_fixed_count": 1, "unread_ops_replies_count": 2, "feedback": [item],
                "next_cursor": "fb_" + "a" * 32}
    page = open_notice(1440, feedback=feedback)
    notice = page.locator("#feedbackNotice")
    notice.locator("#feedbackNoticeClose").click()
    feedback["unread_ops_replies_count"] = 1
    item["unread_ops_replies"] = 0
    page.locator("#feedbackButton").click()
    with page.expect_response(lambda response: response.url.endswith("/api/chat/feedback")
                              and response.request.method == "GET"):
        page.locator("#feedbackOwnTab").click()
    page.locator("#feedbackClose").click()
    assert notice.is_hidden()
