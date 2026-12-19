"""#9407-5 후속: 사이드바는 한 줄기만 스크롤한다.

위 고정부(로고·새 채팅·Claw)와 아래 묶음(도구·계정·약관)은 흐름 안에 있고,
가운데 `.sidebar-upper` 하나가 유일한 스크롤 통로다. 메뉴·프로젝트·최근 대화 칸은
접히지도, 따로 스크롤하지도 않는다(접힘/펼침 모두). 모바일 서랍은 `.sidebar`
자체가 아니라 가운데 `.sidebar-upper` 하나가 스크롤 통로이고, 아래 묶음
(계정·약관)은 흐름 끝에 붙어 늘 화면 안에 보인다.
"""
from __future__ import annotations

import json
import re

import pytest

from _support.glass_browser_9407 import AUTH, calendar_browser, calendar_site
from _support.sidebar_history_open import OPEN_HISTORY_INIT

VIEWPORTS = ((1440, 844), (1440, 900), (1920, 1080), (1440, 768), (768, 1024))
THEMES = ("padiem-glass", "light")

PROJECTS = {"projects": [
    {"id": f"proj_{index:032x}", "name": f"Project {index}"}
    for index in range(10)
]}
HISTORY = {"conversations": [
    {"id": f"chat_{index:032x}", "title": f"History {index}"}
    for index in range(20)
]}

MEASURE = """() => {
  const rect = (node) => { const r = node.getBoundingClientRect(); return {top: r.top, bottom: r.bottom}; };
  const style = (node) => getComputedStyle(node);
  const scrolls = (node) => node.scrollHeight > node.clientHeight + 1;
  const sidebar = document.getElementById('sidebar');
  const upper = document.querySelector('.sidebar-upper');
  const nav = document.getElementById('workspaceNav');
  const menu = document.getElementById('utilSubmenu');
  const history = document.getElementById('historySection');
  const list = document.getElementById('historyList');
  const projects = document.getElementById('projectsSection');
  const tools = document.querySelector('.sidebar-bottom-tools');
  const navBox = rect(nav);
  const rows = [...menu.querySelectorAll('button')];
  return {
    menuHidden: menu.hidden, rows: rows.length,
    rowsInsideNav: rows.every(row => { const r = rect(row); return r.top >= navBox.top - 1 && r.bottom <= navBox.bottom + 1; }),
    menuScrolls: scrolls(menu) || style(menu).overflowY === 'auto',
    navScrolls: scrolls(nav), navOverflow: style(nav).overflowY, navHeight: nav.getBoundingClientRect().height,
    upperOverflow: style(upper).overflowY, upperScrollable: scrolls(upper), upperScrollHeight: upper.scrollHeight,
    projectsOverflow: style(projects).overflowY, projectsScrolls: scrolls(projects),
    sidebarOverflow: style(sidebar).overflowY, sidebarScrollable: scrolls(sidebar),
    historyMin: style(history).minHeight, historyHeight: history.getBoundingClientRect().height,
    projectsMin: style(projects).minHeight, projectsHeight: projects.getBoundingClientRect().height,
    listOverflow: style(list).overflowY, listScrolls: scrolls(list), listScrollbarColor: style(list).scrollbarColor,
    toolsOverflow: style(tools).overflowY, toolsScrolls: scrolls(tools),
    accountBottom: document.querySelector('.sidebar-bottom').getBoundingClientRect().bottom,
    legalBottom: document.querySelector('.sidebar-legal').getBoundingClientRect().bottom,
    viewportHeight: innerHeight
  };
}"""

SCROLL_TO_END = """() => {
  const sidebar = document.getElementById('sidebar');
  const upper = document.querySelector('.sidebar-upper');
  const scroller = getComputedStyle(upper).overflowY === 'auto' ? upper : sidebar;
  scroller.scrollTop = scroller.scrollHeight;
  const last = [...document.querySelectorAll('#utilSubmenu button')].pop();
  last.scrollIntoView({block: 'center'});
  const box = last.getBoundingClientRect(), frame = sidebar.getBoundingClientRect();
  return {scrollTop: scroller.scrollTop, lastInside: box.top >= frame.top - 1 && box.bottom <= frame.bottom + 1};
}"""

SCROLL_TO_END_ACCOUNT = """() => {
  const sidebar = document.getElementById('sidebar');
  const upper = document.querySelector('.sidebar-upper');
  const scroller = getComputedStyle(upper).overflowY === 'auto' ? upper : sidebar;
  scroller.scrollTop = scroller.scrollHeight;
  return {scrollTop: scroller.scrollTop,
          accountBottom: document.querySelector('.sidebar-bottom').getBoundingClientRect().bottom,
          legalBottom: document.querySelector('.sidebar-legal').getBoundingClientRect().bottom,
          viewportHeight: innerHeight};
}"""

TOGGLE = "document.getElementById('utilNavButton').click()"


def _layout(measured):
    keys = ("navScrolls", "navOverflow", "navHeight", "upperOverflow", "upperScrollable",
            "projectsOverflow", "projectsScrolls", "sidebarOverflow", "sidebarScrollable",
            "historyMin", "historyHeight", "projectsMin", "projectsHeight",
            "listOverflow", "listScrolls", "listScrollbarColor", "toolsOverflow", "toolsScrolls",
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
    # Seed the server responses so an in-flight read cannot replace the lists
    # between the initial and restored layout measurements.
    page.route("**/api/projects", lambda route: route.fulfill(status=200, json=PROJECTS))
    page.route(re.compile(r"/api/conversations(?:\?.*)?$"),
               lambda route: route.fulfill(status=200, json=HISTORY))
    try:
        page.goto(calendar_site + "?theme=" + theme, wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=15000)
        page.wait_for_function("""() =>
            document.querySelectorAll('#projectsList .project-row').length === 10 &&
            document.querySelectorAll('#historyList .history-row').length === 20""")
        if not desktop:
            page.evaluate("document.getElementById('mobileMenu').click()")
        collapsed = page.evaluate(MEASURE)
        assert collapsed["menuHidden"], collapsed
        if desktop:
            # Every desktop state has exactly one scrollport: the middle .sidebar-upper.
            assert collapsed["upperOverflow"] == "auto" and collapsed["upperScrollable"], collapsed
            assert collapsed["sidebarOverflow"] == "hidden" and not collapsed["sidebarScrollable"], collapsed
            assert collapsed["navOverflow"] != "auto" and not collapsed["navScrolls"], collapsed
            assert collapsed["projectsOverflow"] != "auto" and not collapsed["projectsScrolls"], collapsed
            assert collapsed["listOverflow"] != "auto" and not collapsed["listScrolls"], collapsed
            assert collapsed["listScrollbarColor"] != "auto", collapsed
            assert collapsed["toolsOverflow"] != "auto" and not collapsed["toolsScrolls"], collapsed
            # The old shared-height budget (min-heights, inner list scroll) is gone.
            assert collapsed["historyMin"] == "0px", collapsed
            assert collapsed["projectsMin"] == "0px", collapsed
        else:
            # Mobile drawer: PR #10009 — 아래 묶음(계정·약관)을 늘 화면에 붙이려고
            # 서랍을 flex 칸으로 두고 가운데 .sidebar-upper 하나만 굴린다.
            assert collapsed["upperOverflow"] == "auto" and collapsed["upperScrollable"], collapsed
            assert collapsed["sidebarOverflow"] == "hidden" and not collapsed["sidebarScrollable"], collapsed
            assert not collapsed["navScrolls"] and not collapsed["projectsScrolls"], collapsed
            assert not collapsed["listScrolls"] and not collapsed["toolsScrolls"], collapsed

        page.evaluate(TOGGLE)
        expanded = page.evaluate(MEASURE)
        assert not expanded["menuHidden"] and expanded["rows"] == 6, expanded
        # Expanded: every submenu row is shown in full, nothing inside scrolls, one stream does.
        assert expanded["rowsInsideNav"], expanded
        assert not expanded["menuScrolls"], expanded
        assert not expanded["navScrolls"] and expanded["navOverflow"] != "auto", expanded
        if desktop:
            assert expanded["upperOverflow"] == "auto" and expanded["upperScrollable"], expanded
            assert expanded["sidebarOverflow"] == "hidden" and not expanded["sidebarScrollable"], expanded
            assert expanded["listOverflow"] != "auto" and not expanded["listScrolls"], expanded
            assert expanded["listScrollbarColor"] != "auto", expanded
        else:
            assert expanded["upperOverflow"] == "auto" and expanded["upperScrollable"], expanded
            assert expanded["sidebarOverflow"] == "hidden" and not expanded["sidebarScrollable"], expanded
            assert not expanded["listScrolls"], expanded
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
