"""#9407-2: calendar tab reading, focus and visual order must match."""
from __future__ import annotations

import json

import pytest

from test_9026_calendar_visual_browser import AUTH, calendar_browser, calendar_site

EXPECTED = ["calendarMonthTab", "calendarWeekTab", "calendarDayTab",
            "calendarTodayTab", "calendarUpcomingTab"]


@pytest.mark.parametrize("width", (390, 1190, 1440, 1920))
def test_calendar_tabs_match_document_visual_and_keyboard_order(
        calendar_browser, calendar_site, width):
    page = calendar_browser.new_page(viewport={"width": width, "height": 900})
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(AUTH)))
    try:
        page.goto(calendar_site + "?theme=padiem-glass", wait_until="domcontentloaded")
        page.evaluate("document.getElementById('calendarNavButton').click()")
        tabs = page.locator(".calendar-tabs [role=tab]")
        assert tabs.count() == 5
        assert tabs.evaluate_all("(tabs) => tabs.map(tab => tab.id)") == EXPECTED
        positions = tabs.evaluate_all("""tabs => tabs.map(tab => {
          const rect = tab.getBoundingClientRect();
          return [Math.round(rect.top), Math.round(rect.left)];
        })""")
        assert positions == sorted(positions), positions
        page.evaluate("document.getElementById('calendarMonthTab').focus()")
        assert page.evaluate("document.activeElement.id") == EXPECTED[0]
        for next_tab in EXPECTED[1:]:
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.id") == next_tab
    finally:
        page.close()
