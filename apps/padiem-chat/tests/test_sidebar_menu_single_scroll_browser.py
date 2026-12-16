"""왼쪽 메뉴: 어느 높이에서도 겹치지 않고, 스크롤 통로는 하나다.

낮은 화면에서 아래 묶음(새 소식·의견 보내기·사용 안내)이 절대 위치로 올라와
최근 대화 제목·목록 위에 겹치던 문제와, 메뉴·프로젝트·최근 대화 칸이 각각
따로 스크롤되던 문제를 막는다.

- 데스크톱: 가운데 `.sidebar-upper` 하나만 스크롤한다. 위 고정부(새 채팅)와
  아래 고정부(계정 줄)는 흐름 안에서 제자리다.
- 모바일(390 폭) 서랍: 서랍(`.sidebar`) 하나가 스크롤 통로다.
- 스크롤 밖으로 잘린 부분은 보이는 상자(클립) 기준으로 잘라 겹침을 잰다.
"""
from __future__ import annotations

import http.server
import json
import re
import threading
from pathlib import Path

import pytest

from _support.sidebar_history_open import OPEN_HISTORY_INIT

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - browser-less job
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
SIZES = ((1366, 768), (1280, 720), (1280, 600), (1024, 576), (1920, 1080), (390, 844))
MEMBER = {
    "ready": True, "authenticated": True, "history_ready": True,
    "user": {"email": "member@example.com", "name": "Member", "picture": ""},
}
PROJECTS = {"projects": [
    {"id": "proj_%032x" % i, "name": "Project %d" % i} for i in range(2)
]}
HISTORY = {"conversations": [
    {"id": "chat_%032x" % i, "title": "History %d" % i} for i in range(12)
]}


class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def local_url():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield "http://127.0.0.1:%d/index.html" % server.server_address[1]
    finally:
        server.shutdown()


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


MEASURE = """() => {
  const sidebar = document.getElementById('sidebar');
  const box = (el) => { const r = el.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, w: r.width, h: r.height}; };
  const clipped = (el) => {
    let r = box(el);
    if (!r.w || !r.h) return null;
    let p = el.parentElement;
    while (p && p !== document.body) {
      const cs = getComputedStyle(p);
      if (['auto', 'scroll', 'hidden'].includes(cs.overflowY)) {
        const pr = box(p);
        const top = Math.max(r.top, pr.top), bottom = Math.min(r.bottom, pr.bottom);
        const left = Math.max(r.left, pr.left), right = Math.min(r.right, pr.right);
        if (bottom <= top || right <= left) return null;
        r = {top, bottom, left, right, w: right - left, h: bottom - top};
      }
      if (p === sidebar) break;
      p = p.parentElement;
    }
    return r;
  };
  const scrollers = [];
  for (const el of [sidebar, ...sidebar.querySelectorAll('*')]) {
    const cs = getComputedStyle(el);
    if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll')
        && el.scrollHeight > el.clientHeight + 1) {
      scrollers.push({id: el.id || el.className || el.tagName, sh: el.scrollHeight, ch: el.clientHeight});
    }
  }
  const leafSelectors = [
    '#newChatButton', '#sidebarSearchButton', '#clawNavButton', '#workspaceNav .side-item',
    '#projectsSection .project-row', '#historyTitle', '#historyList .history-row',
    '.sidebar-bottom-tools .side-item', '.sidebar-account', '.sidebar-legal', '.sidebar-footer',
  ];
  const items = [];
  for (const sel of leafSelectors) for (const el of sidebar.querySelectorAll(sel)) {
    if (el.offsetParent === null) continue;
    const r = clipped(el);
    if (r) items.push({name: sel + ':' + (el.textContent || '').trim().slice(0, 10), r});
  }
  const overlaps = [];
  for (let i = 0; i < items.length; i++) for (let j = i + 1; j < items.length; j++) {
    const a = items[i].r, b = items[j].r;
    const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (ox > 1 && oy > 1) overlaps.push([items[i].name, items[j].name, Math.round(ox), Math.round(oy)]);
  }
  const newChat = box(document.getElementById('newChatButton'));
  const account = box(document.querySelector('.sidebar-account'));
  return {scrollers, overlaps, newChatTop: newChat.top, newChatBottom: newChat.bottom,
          accountTop: account.top, accountBottom: account.bottom, viewportHeight: innerHeight};
}"""

SCROLL_TO_END = """() => {
  const sidebar = document.getElementById('sidebar');
  const upper = document.querySelector('.sidebar-upper');
  const scroller = getComputedStyle(upper).overflowY === 'auto' && upper.scrollHeight > upper.clientHeight + 1
    ? upper : sidebar;
  scroller.scrollTop = scroller.scrollHeight;
  return scroller.scrollTop;
}"""


def _open(browser, local_url, width, height):
    page = browser.new_page(viewport={"width": width, "height": height})
    page.add_init_script(OPEN_HISTORY_INIT)
    page.route("**/api/auth/status", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(MEMBER)))
    page.route("**/api/projects", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(PROJECTS)))
    page.route(re.compile(r"/api/conversations(?:\?.*)?$"), lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(HISTORY)))
    page.goto(local_url + "?theme=light", wait_until="domcontentloaded")
    page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=10000)
    page.wait_for_function(
        "() => document.querySelectorAll('#historyList .history-row').length > 0"
        " && document.querySelectorAll('#projectsList .project-row').length > 0", timeout=10000)
    if width <= 920:
        page.locator("#mobileMenu").click()
        page.wait_for_timeout(300)
    return page


@pytest.mark.parametrize("width,height", SIZES)
def test_sidebar_has_one_scrollport_and_no_overlaps(browser, local_url, width, height):
    page = _open(browser, local_url, width, height)
    try:
        top = page.evaluate(MEASURE)
        assert top["overlaps"] == [], top["overlaps"]
        assert len(top["scrollers"]) == 1, top["scrollers"]
        if width > 920:
            # Top (new chat) and bottom (account) stay put while the middle scrolls.
            assert top["newChatBottom"] <= top["viewportHeight"], top
            assert top["accountBottom"] <= top["viewportHeight"] + 0.5, top
            assert page.evaluate(SCROLL_TO_END) > 0
            bottom = page.evaluate(MEASURE)
            assert bottom["overlaps"] == [], bottom["overlaps"]
            assert len(bottom["scrollers"]) == 1, bottom["scrollers"]
            assert abs(bottom["newChatTop"] - top["newChatTop"]) < 1.0, (top, bottom)
            assert abs(bottom["accountBottom"] - top["accountBottom"]) < 1.0, (top, bottom)
            assert bottom["newChatBottom"] <= bottom["viewportHeight"], bottom
            assert bottom["accountBottom"] <= bottom["viewportHeight"] + 0.5, bottom
        else:
            # Mobile drawer scrolls as one stream; at the end every control is clear.
            assert page.evaluate(SCROLL_TO_END) > 0
            bottom = page.evaluate(MEASURE)
            assert bottom["overlaps"] == [], bottom["overlaps"]
            assert len(bottom["scrollers"]) == 1, bottom["scrollers"]
            assert bottom["accountBottom"] <= bottom["viewportHeight"] + 0.5, bottom
    finally:
        page.close()
