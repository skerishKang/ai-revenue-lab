"""#8954-3: project/history scrollports must not cover help/account controls."""
from __future__ import annotations
import http.server
import json
import os
import threading
from pathlib import Path
import pytest

from _support.sidebar_history_open import OPEN_HISTORY_INIT

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-glass", "padiem-home")
MEMBER = {"ready": True, "authenticated": True, "history_ready": True,
          "user": {"email": "member@example.com", "name": "Member", "picture": ""}}

class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)
    def log_message(self, *args):
        pass

@pytest.fixture(scope="module")
def local_url():
    with http.server.ThreadingHTTPServer(("127.0.0.1", int(os.getenv("CGI_8954_PORT", "0"))), _Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
        finally:
            server.shutdown()
            thread.join(timeout=5)

@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright required")
    with sync_playwright() as pw:
        engine = pw.chromium.launch(headless=True)
        try:
            yield engine
        finally:
            engine.close()

def _populate(page):
    page.evaluate("""() => {
      const projects=document.getElementById('projectsSection');
      const history=document.getElementById('historySection');
      projects.hidden=false; history.hidden=false;
      const p=document.getElementById('projectsList'), h=document.getElementById('historyList');
      p.replaceChildren();h.replaceChildren();
      for(let i=0;i<2;i++){
        const row=document.createElement('div');row.className='project-row';
        row.innerHTML='<button class="project-item" type="button">프로젝트</button><button class="project-manage" type="button">⋯</button>';
        p.append(row);
      }
      for(let i=0;i<12;i++){
        const row=document.createElement('div');row.className='history-row';
        row.innerHTML='<button class="history-item" type="button">대화 제목</button><div class="history-actions"><button class="history-more" type="button">⋯</button></div>';
        h.append(row);
      }
    }""")

@pytest.mark.parametrize("theme", THEMES)
def test_desktop_sidebar_history_and_help_do_not_overlap(browser, local_url, theme):
    page=browser.new_page(viewport={"width":1440,"height":844})
    page.add_init_script(OPEN_HISTORY_INIT)  # the recent list starts folded; this measures its rows
    page.route("**/api/auth/status", lambda r:r.fulfill(
        status=200, content_type="application/json",body=json.dumps(MEMBER)))
    try:
        page.goto(local_url+"?theme="+theme,wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=10000)
        _populate(page)
        result=page.evaluate("""() => {
          const help=document.getElementById('helpNavLink');
          const account=document.querySelector('.sidebar-bottom');
          const list=document.getElementById('historyList');
          const h=help.getBoundingClientRect(),a=account.getBoundingClientRect();
          const s=getComputedStyle(list);
          return {helpBottom:h.bottom, accountTop:a.top, mask:s.maskImage,
            historyScroll:list.scrollHeight>list.clientHeight,
            accountPosition:getComputedStyle(account).position};
        }""")
        assert result["historyScroll"], result
        assert result["helpBottom"] <= result["accountTop"], result
        if theme == "padiem-glass":
            assert result["mask"] == "none", result
        else:
            assert result["mask"] != "none", result
        page.locator("#helpNavLink").scroll_into_view_if_needed(timeout=3000)
        assert page.locator("#helpNavLink").is_visible()
        # Pointer hit-testing must succeed; an overlay may obscure a visible link.
        page.locator("#helpNavLink").click(trial=True, timeout=3000)
    finally:
        page.close()


@pytest.mark.parametrize("theme", THEMES)
def test_expanded_util_submenu_and_history_error_fit_before_account(browser, local_url, theme):
    """#9407-5 (owner decision 2026-12-05, option A): expanded, the whole sidebar scrolls and the submenu is never cut; account stays reachable."""
    page = browser.new_page(viewport={"width": 1440, "height": 844})
    page.add_init_script(OPEN_HISTORY_INIT)  # the recent list starts folded; this measures its rows
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(MEMBER)))
    try:
        page.goto(local_url + "?theme=" + theme, wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=10000)
        _populate(page)
        page.evaluate("""() => {
          const menu = document.getElementById('utilSubmenu');
          menu.replaceChildren();
          for (let i = 0; i < 6; i++) {
            const button = document.createElement('button');
            button.type = 'button'; button.className = 'util-submenu-item';
            button.textContent = '도구 ' + i;
            menu.append(button);
          }
          menu.hidden = false;
          const list = document.getElementById('historyList');
          list.replaceChildren();
          const empty = document.getElementById('historyEmpty');
          empty.textContent = '대화 목록을 불러오지 못했어요';
          empty.hidden = false;
        }""")
        state = page.evaluate("""() => {
          const menu = document.getElementById('utilSubmenu');
          const history = document.getElementById('historySection');
          const error = document.getElementById('historyEmpty');
          const account = document.querySelector('.sidebar-bottom');
          const bottomTools = document.querySelector('.sidebar-bottom-tools');
          const sidebar = document.getElementById('sidebar');
          const menuRect = menu.getBoundingClientRect(), errorRect = error.getBoundingClientRect();
          const accountRect = account.getBoundingClientRect();
          const toolRect = bottomTools.getBoundingClientRect();
          const nav = document.getElementById('workspaceNav');
          return {
            menuScroll: menu.scrollHeight > menu.clientHeight + 1,
            menuOverflow: getComputedStyle(menu).overflowY,
            navScrollable: nav.scrollHeight > nav.clientHeight + 1,
            navOverflow: getComputedStyle(nav).overflowY,
            navTop: nav.getBoundingClientRect().top, navBottom: nav.getBoundingClientRect().bottom,
            menuTop: menuRect.top,
            errorTop: errorRect.top, errorBottom: errorRect.bottom,
            historyTop: history.getBoundingClientRect().top,
            historyBottom: history.getBoundingClientRect().bottom,
            toolTop: toolRect.top, toolBottom: toolRect.bottom,
            accountTop: accountRect.top, accountBottom: accountRect.bottom,
            menuBottom: menuRect.bottom, sidebarScroll: sidebar.scrollTop,
            sidebarScrollable: sidebar.scrollHeight > sidebar.clientHeight + 1,
            viewportHeight: innerHeight
          };
        }""")
        assert not state["menuScroll"] and state["menuOverflow"] != "auto", state
        # Option A: no scroller inside the workspace menu; every submenu row is shown.
        assert not state["navScrollable"] and state["navOverflow"] != "auto", state
        assert state["menuTop"] >= state["navTop"] - 1 and state["menuBottom"] <= state["navBottom"] + 1, state
        assert state["errorTop"] >= state["historyTop"], state
        assert state["errorBottom"] <= state["historyBottom"], state
        assert state["historyBottom"] <= state["toolTop"], state
        assert state["toolBottom"] <= state["accountTop"], state
        # The sidebar itself scrolls, and the account stack is reachable at its end.
        assert state["sidebarScrollable"], state
        after = page.evaluate("""() => {
          const menu = document.getElementById('utilSubmenu');
          const nav = document.getElementById('workspaceNav');
          const sidebar = document.getElementById('sidebar');
          nav.scrollTop = nav.scrollHeight;
          const navScrollTop = nav.scrollTop;
          sidebar.scrollTop = sidebar.scrollHeight;
          return {navScrollTop, menuScrollTop: menu.scrollTop, sidebarScrollTop: sidebar.scrollTop,
                  accountBottom: document.querySelector('.sidebar-bottom').getBoundingClientRect().bottom,
                  viewportHeight: innerHeight};
        }""")
        assert after["navScrollTop"] == 0 and after["menuScrollTop"] == 0, after
        assert after["sidebarScrollTop"] > 0, (state, after)
        assert after["accountBottom"] <= after["viewportHeight"] + 1, (state, after)
    finally:
        page.close()
