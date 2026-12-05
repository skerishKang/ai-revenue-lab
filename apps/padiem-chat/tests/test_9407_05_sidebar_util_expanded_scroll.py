"""#9407-5 (owner decision 2026-12-05, option A): the whole sidebar scrolls only while the utility submenu is expanded."""
from __future__ import annotations

import json

import pytest

from _support.glass_browser_9407 import AUTH, calendar_browser, calendar_site
from _support.sidebar_history_open import OPEN_HISTORY_INIT

VIEWPORTS = ((1440, 844), (1440, 900), (1920, 1080), (1440, 768), (768, 1024))
THEMES = ("padiem-glass", "light")

FILL = """() => {
  const projects = document.getElementById('projectsSection');
  const history = document.getElementById('historySection');
  projects.hidden = false; projects.classList.remove('is-collapsed');
  history.hidden = false; history.classList.remove('is-collapsed');
  document.getElementById('projectsList').innerHTML = Array.from({length: 10}, (_, i) =>
    '<div class="project-row"><button type="button" class="project-item">Project ' + i + '</button></div>').join('');
  document.getElementById('historyList').innerHTML = Array.from({length: 20}, (_, i) =>
    '<div class="history-row"><button type="button" class="history-item">History ' + i + '</button></div>').join('');
  document.getElementById('projectsEmpty').hidden = true;
  document.getElementById('historyEmpty').hidden = true;
}"""

MEASURE = """() => {
  const rect = (node) => { const r = node.getBoundingClientRect(); return {top: r.top, bottom: r.bottom}; };
  const style = (node) => getComputedStyle(node);
  const sidebar = document.getElementById('sidebar');
  const nav = document.getElementById('workspaceNav');
  const menu = document.getElementById('utilSubmenu');
  const history = document.getElementById('historySection');
  const list = document.getElementById('historyList');
  const projects = document.getElementById('projectsSection');
  const navBox = rect(nav);
  const rows = [...menu.querySelectorAll('button')];
  return {
    menuHidden: menu.hidden, rows: rows.length,
    rowsInsideNav: rows.every(row => { const r = rect(row); return r.top >= navBox.top - 1 && r.bottom <= navBox.bottom + 1; }),
    menuScrolls: menu.scrollHeight > menu.clientHeight + 1 || style(menu).overflowY === 'auto',
    navScrolls: nav.scrollHeight > nav.clientHeight + 1, navOverflow: style(nav).overflowY, navHeight: nav.getBoundingClientRect().height,
    sidebarOverflow: style(sidebar).overflowY, sidebarScrollable: sidebar.scrollHeight > sidebar.clientHeight + 1,
    historyMin: style(history).minHeight, historyHeight: history.getBoundingClientRect().height,
    projectsMin: style(projects).minHeight, projectsHeight: projects.getBoundingClientRect().height,
    listOverflow: style(list).overflowY, listScrollbarColor: style(list).scrollbarColor,
    accountBottom: document.querySelector('.sidebar-bottom').getBoundingClientRect().bottom,
    legalBottom: document.querySelector('.sidebar-legal').getBoundingClientRect().bottom,
    viewportHeight: innerHeight
  };
}"""

SCROLL_TO_END = """() => {
  const sidebar = document.getElementById('sidebar');
  sidebar.scrollTop = sidebar.scrollHeight;
  const last = [...document.querySelectorAll('#utilSubmenu button')].pop();
  last.scrollIntoView({block: 'center'});
  const box = last.getBoundingClientRect(), frame = sidebar.getBoundingClientRect();
  return {scrollTop: sidebar.scrollTop, lastInside: box.top >= frame.top - 1 && box.bottom <= frame.bottom + 1};
}"""

SCROLL_TO_END_ACCOUNT = """() => {
  const sidebar = document.getElementById('sidebar');
  sidebar.scrollTop = sidebar.scrollHeight;
  return {scrollTop: sidebar.scrollTop,
          accountBottom: document.querySelector('.sidebar-bottom').getBoundingClientRect().bottom,
          legalBottom: document.querySelector('.sidebar-legal').getBoundingClientRect().bottom,
          viewportHeight: innerHeight};
}"""

TOGGLE = "document.getElementById('utilNavButton').click()"


def _layout(measured):
    keys = ("navScrolls", "navOverflow", "navHeight", "sidebarOverflow", "sidebarScrollable", "historyMin",
            "historyHeight", "projectsMin", "projectsHeight", "listOverflow", "listScrollbarColor",
            "accountBottom", "legalBottom")
    return {key: measured[key] for key in keys}


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width,height", VIEWPORTS)
def test_sidebar_scrolls_as_a_whole_only_while_the_util_submenu_is_expanded(
        calendar_browser, calendar_site, width, height, theme):
    desktop = width > 920
    page = calendar_browser.new_page(viewport={"width": width, "height": height})
    page.add_init_script(OPEN_HISTORY_INIT)
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(AUTH)))
    try:
        page.goto(calendar_site + "?theme=" + theme, wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=15000)
        page.evaluate(FILL)
        if not desktop:
            page.evaluate("document.getElementById('mobileMenu').click()")
        collapsed = page.evaluate(MEASURE)
        assert collapsed["menuHidden"], collapsed
        if desktop:
            # Collapsed: the conversation list keeps its own scrollport and token.
            assert collapsed["historyMin"] == "120px", collapsed
            assert collapsed["projectsMin"] == "90px", collapsed
            assert collapsed["listOverflow"] == "auto", collapsed
            assert collapsed["listScrollbarColor"] != "auto", collapsed

        page.evaluate(TOGGLE)
        expanded = page.evaluate(MEASURE)
        assert not expanded["menuHidden"] and expanded["rows"] == 6, expanded
        # Expanded: every submenu row is shown in full, nothing inside scrolls, the sidebar does.
        assert expanded["rowsInsideNav"], expanded
        assert not expanded["menuScrolls"], expanded
        assert not expanded["navScrolls"] and expanded["navOverflow"] != "auto", expanded
        assert expanded["sidebarOverflow"] == "auto" and expanded["sidebarScrollable"], expanded
        if desktop:
            assert expanded["listOverflow"] == "auto", expanded
            assert expanded["listScrollbarColor"] != "auto", expanded
        reach = page.evaluate(SCROLL_TO_END)
        assert reach["lastInside"], (expanded, reach)
        end = page.evaluate(SCROLL_TO_END_ACCOUNT)
        assert end["scrollTop"] > 0, end
        assert end["accountBottom"] <= end["viewportHeight"] + 1, end
        assert end["legalBottom"] <= end["viewportHeight"] + 1, end

        # Folding it again restores the original layout.
        page.evaluate("document.getElementById('sidebar').scrollTop = 0")
        page.evaluate(TOGGLE)
        again = page.evaluate(MEASURE)
        assert again["menuHidden"], again
        assert _layout(again) == _layout(collapsed), (collapsed, again)
    finally:
        page.close()
