"""#9407-1: all seven month columns fit the desktop calendar card."""
from __future__ import annotations

import json

import pytest

from test_9026_calendar_visual_browser import AUTH, calendar_browser, calendar_site


@pytest.mark.parametrize("width", (1190, 1440, 1920))
def test_glass_month_has_no_horizontal_overflow(calendar_browser, calendar_site, width):
    page = calendar_browser.new_page(viewport={"width": width, "height": 900})
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(AUTH)))
    page.route("**/api/calendar/items?*", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"ok": True, "projection": {"items": []}})))
    page.route("**/api/calendar/today?*", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"ok": True, "projection": {"items": []}})))
    try:
        page.goto(calendar_site + "?theme=padiem-glass", wait_until="domcontentloaded")
        page.evaluate("document.getElementById('calendarNavButton').click()")
        page.locator(".calendar-month-grid .calendar-visual-day").first.wait_for(timeout=15000)
        page.locator("#calendarMonthTab").click()
        geometry = page.evaluate("""() => {
          const viewport = document.querySelector('.calendar-visual');
          const cells = [...document.querySelectorAll('.calendar-month-grid .calendar-visual-day')];
          const visual = viewport.getBoundingClientRect();
          const day = cells[6].getBoundingClientRect();
          return {columns: cells.length, overflow: viewport.scrollWidth - viewport.clientWidth,
                  seventhRight: day.right, visualRight: visual.right};
        }""")
        assert geometry["columns"] >= 7, geometry
        assert geometry["overflow"] <= 1, geometry
        assert geometry["seventhRight"] <= geometry["visualRight"] + 1, geometry
    finally:
        page.close()
