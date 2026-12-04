"""#9407-6: a signed-in sidebar never announces a false "nothing saved"; guests and the collapse control keep their contract."""
from __future__ import annotations

import json

import pytest

from _support.glass_browser_9407 import AUTH, calendar_browser, calendar_site
from _support.sidebar_history_open import OPEN_HISTORY_INIT

GUEST = {"ready": True, "authenticated": False, "history_ready": False}
PROJECT_NOTE = "아직 프로젝트가 없습니다"
HISTORY_NOTE = "저장된 대화가 없습니다"
WIDTHS = (390, 1190, 1440, 1920)


def _json(route, body, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def _open(browser, site, width, auth, projects, conversations):
    """Open the app; both list reads answer through *projects* and *conversations*."""
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.add_init_script(OPEN_HISTORY_INIT)
    page.route("**/api/auth/status", lambda route: _json(route, auth))
    page.route("**/api/projects*", lambda route: projects(route))
    page.route("**/api/conversations*", lambda route: conversations(route))
    with page.expect_response(lambda r: "/api/auth/status" in r.url):
        page.goto(site + "?theme=padiem-glass", wait_until="domcontentloaded")
    if auth["authenticated"]:
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=15000)
        page.evaluate("new Promise(resolve => setTimeout(resolve, 400))")
    if width <= 920:
        page.evaluate("document.getElementById('mobileMenu').click()")
    return page


def _note_state(page):
    return page.evaluate("""() => Object.fromEntries(['projectsEmpty', 'historyEmpty'].map(id => {
      const node = document.getElementById(id);
      return [id, {rendered: node.getClientRects().length > 0, display: getComputedStyle(node).display}];
    }))""")


@pytest.mark.parametrize("width", WIDTHS)
def test_signed_in_failed_reads_do_not_announce_empty_lists(calendar_browser, calendar_site, width):
    page = _open(calendar_browser, calendar_site, width, AUTH,
                 lambda route: _json(route, {"ok": False}, 503),
                 lambda route: _json(route, {"ok": False}, 503))
    try:
        snapshot = page.locator("#sidebar").aria_snapshot()
        assert PROJECT_NOTE not in snapshot, snapshot
        assert HISTORY_NOTE not in snapshot, snapshot
        states = _note_state(page)
        assert not states["projectsEmpty"]["rendered"], states
        assert not states["historyEmpty"]["rendered"], states
    finally:
        page.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_signed_in_lists_with_data_show_rows_and_no_empty_notes(calendar_browser, calendar_site, width):
    page = _open(
        calendar_browser, calendar_site, width, AUTH,
        lambda route: _json(route, {"projects": [{"id": "p1", "name": "Existing project"}]}),
        lambda route: _json(route, {"conversations": [{
            "id": "c1", "title": "Existing conversation", "pinned": False,
            "updated_at": "2026-12-04T00:00:00Z"}], "next_cursor": None, "has_tool": False}))
    try:
        snapshot = page.locator("#sidebar").aria_snapshot()
        assert "Existing project" in snapshot, snapshot
        assert "Existing conversation" in snapshot, snapshot
        assert PROJECT_NOTE not in snapshot, snapshot
        assert HISTORY_NOTE not in snapshot, snapshot
        states = _note_state(page)
        assert not states["projectsEmpty"]["rendered"], states
        assert not states["historyEmpty"]["rendered"], states
    finally:
        page.close()


@pytest.mark.parametrize("width", (1190, 1440, 1920))
def test_guest_still_sees_the_honestly_empty_groups(calendar_browser, calendar_site, width):
    page = _open(calendar_browser, calendar_site, width, GUEST,
                 lambda route: _json(route, {"ok": False}, 401),
                 lambda route: _json(route, {"ok": False}, 401))
    try:
        page.locator(".sidebar-account[data-account-state='guest']").wait_for(timeout=15000)
        states = _note_state(page)
        assert states["projectsEmpty"]["rendered"], states
        assert states["historyEmpty"]["rendered"], states
    finally:
        page.close()


@pytest.mark.parametrize("width", (1190, 1440, 1920))
def test_sidebar_collapse_control_stays_wired_to_the_sidebar(calendar_browser, calendar_site, width):
    page = _open(calendar_browser, calendar_site, width, AUTH,
                 lambda route: _json(route, {"projects": []}),
                 lambda route: _json(route, {"conversations": [], "next_cursor": None, "has_tool": False}))
    try:
        collapse = page.locator("#sidebarCollapseButton")
        assert collapse.get_attribute("aria-controls") == "sidebar"
        assert page.locator("#sidebar").count() == 1
        assert collapse.get_attribute("aria-label") == "사이드바 접기"
        assert collapse.get_attribute("aria-expanded") == "true"
        assert collapse.aria_snapshot().strip() == '- button "사이드바 접기" [expanded]'
    finally:
        page.close()
