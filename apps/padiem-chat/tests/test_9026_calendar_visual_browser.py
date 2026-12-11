"""Calendar visual behavior at mobile and desktop widths (#9026 / #8871)."""
from __future__ import annotations

import json
import threading
from datetime import date, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
AUTH = {"ready": True, "authenticated": True, "history_ready": True,
        "user": {"email": "calendar-fixture@example.com", "name": "Fixture", "picture": ""}}


class StaticHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        return


@pytest.fixture(scope="module")
def calendar_site():
    with ThreadingHTTPServer(("127.0.0.1", 0), StaticHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture(scope="module")
def calendar_browser():
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


@pytest.mark.parametrize("theme", ("light", "dark"))
@pytest.mark.parametrize("width", (390, 1440))
def test_month_overflow_and_error_keep_navigation_and_readability(
    calendar_browser, calendar_site, theme, width
):
    page = calendar_browser.new_page(viewport={"width": width, "height": 844})
    active = {"error": False}
    seen = {"item_date": ""}
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(AUTH)))

    def calendar_request(route):
        # 달력은 여는 달의 범위를 요청하므로 항목 날짜는 요청 시작일에서 만든다.
        # 고정 날짜는 달이 바뀌면 범위 밖이 되어 칸이 생기지 않는다.
        if active["error"]:
            route.fulfill(status=400, content_type="application/json",
                          body=json.dumps({"ok": False}))
            return
        starts = parse_qs(urlparse(route.request.url).query).get("start_date") or []
        if starts:
            year, month, day = (int(part) for part in starts[0].split("-"))
            seen["item_date"] = (date(year, month, day) + timedelta(days=27)).isoformat()
        items = [{"date": seen["item_date"], "item_type": "task",
                  "title": f"Meeting item {index + 1}", "summary": None,
                  "all_day": True, "source_type": "task"}
                 for index in range(8)] if seen["item_date"] else []
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "projection": {"items": items}}))

    page.route("**/api/calendar/items?*", calendar_request)
    page.route("**/api/calendar/today?*", calendar_request)
    try:
        page.goto(calendar_site + "?theme=" + theme, wait_until="domcontentloaded")
        page.evaluate('document.getElementById("calendarNavButton").click()')
        page.wait_for_function("""() => !!document.querySelector(
          '[data-calendar-date] .calendar-visual-more')""", timeout=15000)
        item_date = page.evaluate("""() => document.querySelector(
          '[data-calendar-date] .calendar-visual-more')
          .closest('[data-calendar-date]').getAttribute('data-calendar-date')""")
        range_label = page.locator("#calendarRangeLabel").inner_text()
        range_start = date.fromisoformat(range_label.split(" - ")[0])
        assert item_date == (range_start + timedelta(days=27)).isoformat(), (
            item_date, range_label)
        day = page.locator(f'[data-calendar-date="{item_date}"]')
        day.locator(".calendar-visual-more").wait_for(timeout=15000)
        style = day.evaluate("""el => {
          const event = el.querySelector('.calendar-visual-event');
          const more = el.querySelector('.calendar-visual-more');
          const today = document.querySelector('.calendar-visual-day.is-today .calendar-visual-date');
          return {
            cellWidth:el.getBoundingClientRect().width,
            labelWidth:event.getBoundingClientRect().width,
            eventWhiteSpace:getComputedStyle(event).whiteSpace,
            moreText:more.textContent, moreRole:more.getAttribute('role'),
            moreTabIndex:more.getAttribute('tabindex'),
            todayRadius:today ? getComputedStyle(today).borderRadius : ''
          };
        }""")
        assert style["cellWidth"] >= 80 and style["labelWidth"] >= 60, style
        assert style["eventWhiteSpace"] == "nowrap"
        assert (style["moreText"], style["moreRole"], style["moreTabIndex"]) == (
            "+6", "button", "0")
        assert style["todayRadius"] == "999px"
        day.locator(".calendar-visual-more").click(timeout=4000)
        page.wait_for_function("""() => document.getElementById(
          'calendarDayTab').getAttribute('aria-selected')==='true'""")
        assert page.locator("#calendarRangeLabel").inner_text() == item_date
        active["error"] = True
        page.evaluate('document.getElementById("calendarRefresh").click()')
        page.locator("#calendarErrorBox").wait_for(state="visible", timeout=15000)
        error = page.evaluate("""() => {
          const title=document.getElementById('calendarViewTitle').getBoundingClientRect();
          const box=document.getElementById('calendarErrorBox').getBoundingClientRect();
          const copy=document.getElementById('calendarError');
          const retry=document.getElementById('calendarRetry');
          return {belowTitle:box.top>=title.bottom-3,
            whiteSpace:getComputedStyle(copy).whiteSpace,
            textOverflow:getComputedStyle(copy).textOverflow,
            retryVisible:retry.getClientRects().length>0};
        }""")
        assert error == {"belowTitle": True, "whiteSpace": "normal",
                         "textOverflow": "clip", "retryVisible": True}, error
    finally:
        page.close()
