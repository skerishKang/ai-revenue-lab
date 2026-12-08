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

CONVS = {"ok": True, "conversations": [
    {"id": f"c{i:02d}", "title": f"대화 제목", "pinned": False,
     "updated_at": "2026-12-06T09:00:00Z"}
    for i in range(12)
]}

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
    # #9612: 행은 데이터 모듈이 그린 뒤에 측정한다. 직접 DOM을 채우면
    # 구역의 3개 표시 규칙과 flex 예산을 우회해 실제 화면과 어긋난다.
    # 대신 라우트(/api/conversations)가 돌려준 행을 그대로 두고,
    # 목록이 위쪽 묶음 안에서 스크롤되는지 본다.
    page.wait_for_timeout(600)

@pytest.mark.parametrize("theme", THEMES)
def test_desktop_sidebar_history_and_help_do_not_overlap(browser, local_url, theme):
    page=browser.new_page(viewport={"width":1440,"height":844})
    page.add_init_script(OPEN_HISTORY_INIT)  # the recent list starts folded; this measures its rows
    page.route("**/api/auth/status", lambda r:r.fulfill(
        status=200, content_type="application/json",body=json.dumps(MEMBER)))
    page.route("**/api/conversations*", lambda r:r.fulfill(
        status=200, content_type="application/json",body=json.dumps(CONVS)))
    try:
        page.goto(local_url+"?theme="+theme,wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=10000)
        _populate(page)
        result=page.evaluate("""() => {
          const account=document.querySelector('.sidebar-bottom');
          const list=document.getElementById('historyList');
          const upper=document.querySelector('.sidebar-upper');
          const s=getComputedStyle(list);
          const item = id => { const el=document.getElementById(id); const r=el.getBoundingClientRect();
            return {top:r.top, bottom:r.bottom}; };
          const a=account.getBoundingClientRect();
          const toolIds=['newsButton','feedbackButton','helpNavLink'];
          const items={};
          for (const id of toolIds) items[id]=item(id);
          return {mask:s.maskImage,
            historyScroll:list.scrollHeight>list.clientHeight,
            upperScroll: upper ? upper.scrollHeight>upper.clientHeight : list.scrollHeight>list.clientHeight,
            accountPosition:getComputedStyle(account).position,
            bundle:{top:a.top, bottom:a.bottom}, items,
            upperBounds: upper ? {top:upper.getBoundingClientRect().top, bottom:upper.getBoundingClientRect().bottom} : null,
            viewport: innerHeight};
        }""")
        # #9612: 위쪽 묶음이 스크롤 통로다. 목록 자체는 내용 높이를 가진다.
        assert result["upperScroll"], result
        # #9612: 세 항목은 계정 묶음 안에 있다(위끝 >= 묶음 위끝-1, 아래끝 <= 계정 행 위끝+1).
        # 원래 단언(helpBottom <= accountTop)은 사용 안내가 묶음 밖 도구 행이던
        # 시절의 배치라 지금 구조에서는 성립하지 않는다.
        b=result["bundle"]
        profTop = None
        for _id, _r in result["items"].items():
            assert _r["top"] >= b["top"] - 1, result
        acc = page.evaluate("""() => {
          const el=document.querySelector('.sidebar-account');
          const r=el.getBoundingClientRect();
          return {top:r.top, bottom:r.bottom};
        }""")
        for _id, _r in result["items"].items():
            assert _r["bottom"] <= acc["top"] + 1, result
        # 위쪽 구역 묶음은 아래 묶음 위끝과 겹치지 않는다.
        assert result["upperBounds"]["bottom"] <= b["top"] + 1, result
        # 짧은 화면에서는 아래 묶음이 화면 안에 있다.
        assert b["bottom"] <= result["viewport"] + 1, result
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
    page.route("**/api/conversations*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(CONVS)))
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
            sidebarScrollable: (document.querySelector('.sidebar-upper') || sidebar).scrollHeight > (document.querySelector('.sidebar-upper') || sidebar).clientHeight + 1,
            viewportHeight: innerHeight
          };
        }""")
        assert not state["menuScroll"] and state["menuOverflow"] != "auto", state
        # Option A: no scroller inside the workspace menu; every submenu row is shown.
        assert not state["navScrollable"] and state["navOverflow"] != "auto", state
        assert state["menuTop"] >= state["navTop"] - 1 and state["menuBottom"] <= state["navBottom"] + 1, state
        assert state["errorTop"] >= state["historyTop"], state
        assert state["errorBottom"] <= state["historyBottom"], state
        # #9612: 세 항목은 계정 묶음 안에 있다. 원래 단언
        # (historyBottom <= toolTop)은 도구 행이 구역 아래 별도 묶음에 있던
        # 시절의 배치라 지금 구조에서는 성립하지 않는다.
        data = page.evaluate("""() => {
          const account=document.querySelector('.sidebar-bottom');
          const prof=document.querySelector('.sidebar-account');
          const upper=document.querySelector('.sidebar-upper');
          const a=account.getBoundingClientRect(), pr=prof.getBoundingClientRect();
          const items={};
          for (const id of ['newsButton','feedbackButton','helpNavLink']) {
            const r=document.getElementById(id).getBoundingClientRect();
            items[id]={top:r.top, bottom:r.bottom};
          }
          return {bundle:{top:a.top, bottom:a.bottom}, profTop:pr.top,
                  upperBottom: upper ? upper.getBoundingClientRect().bottom : null, items,
                  viewport: innerHeight};
        }""")
        for _id, _r in data["items"].items():
            assert _r["top"] >= data["bundle"]["top"] - 1, data
            assert _r["bottom"] <= data["profTop"] + 1, data
        assert data["upperBottom"] <= data["bundle"]["top"] + 1, data
        assert data["bundle"]["bottom"] <= data["viewport"] + 1, data
        # #9612: 위쪽 묶음이 스크롤하고 계정 묶음은 화면 안에 고정된다.
        assert state["sidebarScrollable"], state
        after = page.evaluate("""() => {
          const menu = document.getElementById('utilSubmenu');
          const nav = document.getElementById('workspaceNav');
          const sidebar = document.getElementById('sidebar');
          nav.scrollTop = nav.scrollHeight;
          const navScrollTop = nav.scrollTop;
          const upper = document.querySelector('.sidebar-upper');
          if (upper) upper.scrollTop = upper.scrollHeight; else sidebar.scrollTop = sidebar.scrollHeight;
          return {navScrollTop, menuScrollTop: menu.scrollTop, sidebarScrollTop: upper ? upper.scrollTop : sidebar.scrollTop,
                  accountBottom: document.querySelector('.sidebar-bottom').getBoundingClientRect().bottom,
                  viewportHeight: innerHeight};
        }""")
        assert after["navScrollTop"] == 0 and after["menuScrollTop"] == 0, after
        assert after["sidebarScrollTop"] > 0, (state, after)
        assert after["accountBottom"] <= after["viewportHeight"] + 1, (state, after)
    finally:
        page.close()
