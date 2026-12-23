"""#261223: a remembered English screen shows no Korean on the first paint."""
from __future__ import annotations

import json
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

STATIC = Path(__file__).resolve().parents[1] / "static"
KEY = "padiem.chat.locale"
GUEST = {
    "ok": True, "ready": True, "authenticated": False,
    "member_grade": "free", "history_ready": False,
    "project_files_ready": False, "shared_login_enabled": True,
    "shared_session_present": False, "session_state": "guest",
}
SIGNED = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "홍대표", "email": "rep@example.com"},
    "member_grade": "free", "history_ready": True,
    "project_files_ready": True, "shared_login_enabled": True,
    "shared_session_present": True, "session_state": "signed_in",
}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/") or path == "/health":
            if path == "/api/auth/status":
                status = SIGNED if getattr(self.server, "signed_in", False) else GUEST
            elif path == "/api/admin/session":
                status = {"ok": True, "authenticated": True, "role": None,
                          "site_feedback_sites": [], "capabilities": {
                              "chat_admin": False, "site_feedback_admin": False}}
            elif path == "/api/b66/admin/me":
                status = {"ok": True, "state": "not_admin"}
            else:
                status = {
                    "ok": True, "ready": True, "list": [], "items": [],
                    "selection": {"tier": "free"}, "providers": [], "credentials": [],
                    "runtime": {}, "links": [], "projects": [], "news": [], "unread": 0,
                }
            body = json.dumps(status).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/app.js" and getattr(self.server, "delay_app", False):
            time.sleep(2.5)
        super().do_GET()


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.delay_app = False
    httpd.signed_in = False
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield httpd
    finally:
        httpd.shutdown()


def _page(browser, locale=None):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.route("https://**/*", lambda route: route.abort())
    if locale is not None:
        page.add_init_script(
            "try{window.localStorage.setItem(%r,%r)}catch(e){}" % (KEY, locale))
    return page


def _url(httpd):
    return f"http://127.0.0.1:{httpd.server_address[1]}/index.html"


def _screen_state(page):
    return page.evaluate("""() => {
      const body = document.body;
      const button = document.getElementById('newChatButton');
      const box = button ? button.getBoundingClientRect() : null;
      const style = body ? getComputedStyle(body) : null;
      return {
        lang: document.documentElement.lang,
        text: body ? body.innerText : '',
        visible: !!(button && box && box.width > 0 && box.height > 0
          && style && style.display !== 'none' && style.visibility !== 'hidden'
          && parseFloat(style.opacity || '1') > 0),
        stored: Object.keys(localStorage),
      };
    }""")


def test_remembered_english_paints_english_before_the_later_boot_script(server):
    server.delay_app = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = _page(browser, "en")
        page.goto(_url(server), wait_until="commit", timeout=45000)
        page.wait_for_timeout(900)
        state = _screen_state(page)
        browser.close()
    assert state["visible"]
    assert state["lang"] == "en"
    assert "New chat" in state["text"]
    assert not any("\uac00" <= ch <= "\ud7a3" for ch in state["text"]), state["text"][:200]
    assert state["stored"] == [KEY]


def test_korean_and_first_visit_still_paint_korean(server):
    server.delay_app = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for locale in (None, "ko"):
            page = _page(browser, locale)
            page.goto(_url(server), wait_until="commit", timeout=45000)
            page.wait_for_timeout(900)
            state = _screen_state(page)
            page.close()
            assert state["visible"]
            assert state["lang"] == "ko"
            assert "새 채팅" in state["text"]
            assert state["stored"] == ([] if locale is None else [KEY])
        browser.close()


def test_the_screen_stays_visible_when_the_language_file_does_not_load(server):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for blocked in ("**/locale.js", "**/locale-common.js"):
            page = _page(browser, "en")
            page.route(blocked, lambda route: route.abort())
            page.goto(_url(server), wait_until="load", timeout=45000)
            page.wait_for_timeout(150)
            state = _screen_state(page)
            page.close()
            assert state["visible"], blocked
            assert state["text"].strip(), blocked
        browser.close()


def test_pc_starter_status_survives_back_and_language_switch(server):
    real_states = {"로그인하면 쓸 수 있어요", "Sign in to use"}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = _page(browser, "ko")
        page.goto(_url(server), wait_until="load", timeout=45000)
        page.wait_for_timeout(300)
        line = page.locator("#pcConnectStarter [data-pc-connect-state]")
        painted = line.inner_text()
        assert painted in real_states, painted
        back_text = page.evaluate("""() => {
          history.replaceState(null, "", "/index.html?lang=ko");
          window.dispatchEvent(new PopStateEvent("popstate"));
          return document.querySelector(
            "#pcConnectStarter [data-pc-connect-state]").textContent;
        }""")
        assert back_text == painted, back_text
        seen = page.evaluate("""() => {
          const line = document.querySelector("#pcConnectStarter [data-pc-connect-state]");
          const seen = [];
          window.__padiemLocale.apply("en", false);
          seen.push(line.textContent);
          window.__padiemLocale.apply("ko", false);
          seen.push(line.textContent);
          return seen;
        }""")
        assert all(text in real_states for text in seen), seen
        browser.close()


_COLLECT_KOREAN = """() => {
  const hasKo = (s) => /[가-힣]/.test(s || '');
  const shown = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    if (cs.display === 'none' || cs.visibility === 'hidden'
        || parseFloat(cs.opacity || '1') === 0) return false;
    if (r.width === 0 || r.height === 0) return false;
    let p = el;
    while (p) {
      if (p.hidden || (p.getAttribute && p.getAttribute('aria-hidden') === 'true')) {
        return false;
      }
      p = p.parentElement;
    }
    return true;
  };
  const out = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const value = (node.nodeValue || '').trim();
    if (!value || !hasKo(value)) continue;
    const el = node.parentElement;
    if (!shown(el)) continue;
    out.push('text|' + (el.id ? '#' + el.id : el.tagName.toLowerCase())
      + '|' + value.slice(0, 80));
  }
  for (const el of document.querySelectorAll('[aria-label],[title],[placeholder]')) {
    if (!shown(el)) continue;
    for (const attr of ['aria-label', 'title', 'placeholder']) {
      const value = el.getAttribute(attr);
      if (value && hasKo(value)) {
        out.push(attr + '|' + (el.id ? '#' + el.id : el.tagName.toLowerCase())
          + '|' + value.slice(0, 80));
      }
    }
  }
  return [...new Set(out)];
}"""

# Korean strings visible on main 70e3b3b9f after the same interactions
# (initial + util, voice, feedback, news, library, trash opened).
_MAIN_KOREAN_BASELINE = frozenset({
    "aria-label|#attachmentButton|파일 붙이기",
    "aria-label|#documentFormatsToggle|지원 형식",
    "aria-label|#historyToggleButton|최근 대화 접기",
    "aria-label|#historyTrashToggleButton|휴지통 보기",
    "aria-label|#projectsToggleButton|프로젝트 접기",
    "text|#accountName|홍대표",
    "text|button|다시 시도",
    "text|span|대화 목록을 불러오지 못했어요",
    "title|#historyToggleButton|최근 대화 접기",
    "title|#projectsToggleButton|프로젝트 접기",
})


def _signed_in_server(server):
    server.signed_in = True


def test_english_after_every_script_has_no_new_korean_than_main(server):
    server.signed_in = True
    actions = (None, "#utilNavButton", "#voiceWaveformButton", "#voiceMicButton",
               "#feedbackButton", "#newsButton", "#filesNavButton",
               "#historyTrashToggleButton")
    seen = set()
    replayed = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for selector in actions:
            page = _page(browser, "en")
            page.add_init_script(
                "window.addEventListener('padiem:localechange', "
                "(event) => { window.__localeReplayDetail = event.detail || null; });")
            page.goto(_url(server), wait_until="load", timeout=45000)
            page.wait_for_timeout(350)
            if selector:
                loc = page.locator(selector).first
                if loc.count() and loc.is_visible():
                    try:
                        loc.click(timeout=1500)
                        page.wait_for_timeout(350)
                    except Exception:
                        pass
            seen.update(page.evaluate(_COLLECT_KOREAN))
            detail = page.evaluate("window.__localeReplayDetail")
            if isinstance(detail, dict) and detail.get("replay") is True:
                replayed.append(detail.get("lang"))
            page.close()
        browser.close()
    assert seen - _MAIN_KOREAN_BASELINE == set()
    assert replayed == ["en"] * len(actions)
