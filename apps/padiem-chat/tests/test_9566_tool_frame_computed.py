"""#9566 PR0 — 도구 화면 공통 틀(tool-frame.css)의 계산 값 고정 시험.

공통 틀 규칙(F1 작업판 폭, F2 머리글 높이, F3 밑줄 탭, F4 주요 단추,
F5 빈 상태, F6 창 틀)을 실제 Chromium 계산 값으로 본다. 문자열 검사가
아니다. 다섯 테마 × 1440·390에서 잰다.

- 머리글 높이는 넓은 화면에서 88px이고, 설명 줄 높이는 20px를 예약한다.
- 주요 단추 채움은 var(--accent)와 같고, 비활성은 var(--accent-soft)이다.
- 선택된 탭 밑줄은 var(--accent) 2px이며, 칩 선택도 같은 채움을 쓴다.
- 창은 넓은 화면에서 620px(큰 창 760px), 좁은 화면에서 화면 전체
  높이 시트(너비 390px, 높이 844px)가 된다.
- 작업판은 넓은 화면에서 1000px 폭이다. 유리 테마는 공통 판 토큰이
  좁혀진 값을 읽으므로 정확한 폭 대신 양수만 확인한다.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright  # noqa: E402
except ImportError:  # 브라우저 없는 환경에서도 수집은 되게 한다.
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None,
                                reason="playwright is not installed in this lane")

STATIC = Path(__file__).resolve().parents[1] / "static"

THEMES = ["light", "dark", "cinematic", "padiem-home", "padiem-glass"]
WIDTHS = [(1440, 900), (390, 844)]

GUEST_STATUS = {
    "ready": True, "authenticated": False, "user": None,
    "session_state": "guest", "shared_login_enabled": False,
    "shared_session_present": False, "status_reachable": True,
    "history_ready": False, "project_files_ready": False,
    "model_requires_session": False,
}

FETCH_STUB = """
(() => {
  const realFetch = window.fetch ? window.fetch.bind(window) : null;
  const JSON_HEADERS = { 'content-type': 'application/json' };
  const answer = (body, status) => Promise.resolve(new Response(JSON.stringify(body), {
    status: status, statusText: 'OK', headers: JSON_HEADERS,
  }));
  const offline = () => Promise.resolve(new Response('{"ok":false}', {
    status: 404, statusText: 'Not Found', headers: JSON_HEADERS,
  }));
  const AUTH_STATUS = __AUTH__;
  window.fetch = (input, init) => {
    const url = String(typeof input === 'string' ? input : (input && input.url) || '');
    if (!url.includes('/api/')) return realFetch ? realFetch(input, init) : offline();
    if (url.includes('/api/auth/status')) return answer(AUTH_STATUS, 200);
    return offline();
  };
})();
""".replace("__AUTH__", json.dumps(GUEST_STATUS))

FIXTURE_JS = """() => {
  const old = document.getElementById('toolFrameFixture9566');
  if (old) old.remove();
  const root = document.createElement('div');
  root.id = 'toolFrameFixture9566';
  root.innerHTML = `
    <section class="tool-view">
      <div class="tool-head">
        <div class="tool-head-text">
          <p class="tool-kicker">Padiem Util</p>
          <h1 class="tool-title">유틸</h1>
          <p class="tool-desc">자주 쓰는 도구 모음</p>
        </div>
        <div class="tool-head-actions">
          <button type="button" class="tool-primary">새로 만들기</button>
        </div>
      </div>
      <div class="tool-tabs" role="tablist">
        <button type="button" class="tool-tab" role="tab" aria-selected="true">월</button>
        <button type="button" class="tool-tab" role="tab" aria-selected="false">주</button>
      </div>
      <div class="tool-chips">
        <button type="button" class="tool-chip" aria-selected="true">전체</button>
      </div>
      <button type="button" class="tool-primary" id="tfEnabled">보내기</button>
      <button type="button" class="tool-primary" id="tfDisabled" disabled>보내기</button>
      <div class="tool-empty"><span class="tool-empty-title">아직 없습니다</span>안내 문구</div>
    </section>
    <div class="tool-dialog" id="tfDialog">
      <div class="tool-dialog-head"><h2 class="tool-dialog-title">의견 보내기</h2></div>
      <div class="tool-dialog-body">본문</div>
      <div class="tool-dialog-foot"><button type="button" class="tool-primary">보내기</button></div>
    </div>
    <div class="tool-dialog is-large" id="tfDialogLarge">큰 창</div>`;
  document.body.appendChild(root);
  return true;
}"""

REMOVE_JS = "() => { const el = document.getElementById('toolFrameFixture9566'); if (el) el.remove(); }"

READ_JS = """() => {
  const root = document.getElementById('toolFrameFixture9566');
  const q = (sel, base) => (base || root).querySelector(sel);
  const rect = (el) => {
    if (!el) return null;
    const b = el.getBoundingClientRect();
    return {w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10};
  };
  const probeRgb = (value) => {
    const probe = document.createElement('span');
    probe.style.color = value;
    root.appendChild(probe);
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
  };
  const cs = (el) => getComputedStyle(el);
  const enabled = q('#tfEnabled');
  const disabled = q('#tfDisabled');
  const tabs = [...root.querySelectorAll('.tool-tab')];
  const selAfter = getComputedStyle(tabs[0], '::after');
  const unselAfter = getComputedStyle(tabs[1], '::after');
  const empty = q('.tool-empty');
  return {
    accentRgb: probeRgb('var(--accent)'),
    accentSoftRgb: probeRgb('var(--accent-soft)'),
    accentStrongRgb: probeRgb('var(--accent-strong)'),
    view: rect(q('.tool-view')),
    head: rect(q('.tool-head')),
    kickerDisplay: cs(q('.tool-kicker')).display,
    descWhiteSpace: cs(q('.tool-desc')).whiteSpace,
    descMinHeight: cs(q('.tool-desc')).minHeight,
    primaryBg: cs(enabled).backgroundColor,
    primaryDisabledBg: cs(disabled).backgroundColor,
    chipBg: cs(q('.tool-chip')).backgroundColor,
    tabSelectedColor: cs(tabs[0]).color,
    tabSelectedAfterBg: selAfter.backgroundColor,
    tabSelectedAfterH: selAfter.height,
    tabUnselectedAfterBg: unselAfter.backgroundColor,
    emptyBorderStyle: cs(empty).borderTopStyle,
    dialog: rect(q('#tfDialog')),
    dialogLarge: rect(q('#tfDialogLarge')),
  };
}"""


class _StaticHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)


_BROWSER = None
_CONTEXT = None
_PAGES = {}


@pytest.fixture(scope="module", autouse=True)
def _browser_pool():
    global _BROWSER, _CONTEXT
    with sync_playwright() as playwright:
        _BROWSER = playwright.chromium.launch()
        _CONTEXT = _BROWSER.new_context(reduced_motion="reduce")
        _CONTEXT.route("**/*", lambda route_obj: route_obj.continue_()
                       if "127.0.0.1" in route_obj.request.url else route_obj.abort())
        _CONTEXT.add_init_script(FETCH_STUB)
        try:
            yield
        finally:
            for page in _PAGES.values():
                page.close()
            _PAGES.clear()
            _CONTEXT.close()
            _BROWSER.close()
            _BROWSER = None
            _CONTEXT = None


def _page(width, height):
    page = _PAGES.get((width, height))
    if page is None:
        page = _CONTEXT.new_page()
        page.set_viewport_size({"width": width, "height": height})
        _PAGES[(width, height)] = page
    return page


def _measure(page, base_url, theme):
    page.goto(f"{base_url}?theme={theme}", wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    page.evaluate(
        "t => document.documentElement.setAttribute('data-theme', t)", theme)
    page.evaluate(FIXTURE_JS)
    page.evaluate(
        "() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")
    try:
        return page.evaluate(READ_JS)
    finally:
        page.evaluate(REMOVE_JS)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width,height", WIDTHS)
def test_tool_frame_computed_values(site, theme, width, height):
    values = _measure(_page(width, height), site, theme)
    problems = []

    def check(label, actual, expected):
        if actual != expected:
            problems.append(f"{label}: {actual!r} != {expected!r}")

    check("primary bg is --accent", values["primaryBg"], values["accentRgb"])
    check("disabled primary bg is --accent-soft",
          values["primaryDisabledBg"], values["accentSoftRgb"])
    check("selected chip bg is --accent", values["chipBg"], values["accentRgb"])
    check("selected tab underline bg is --accent",
          values["tabSelectedAfterBg"], values["accentRgb"])
    check("selected tab underline height", values["tabSelectedAfterH"], "2px")
    check("unselected tab underline is transparent",
          values["tabUnselectedAfterBg"], "rgba(0, 0, 0, 0)")
    check("selected tab text is --accent-strong",
          values["tabSelectedColor"], values["accentStrongRgb"])
    check("empty border style", values["emptyBorderStyle"], "dashed")
    check("desc min-height reserved", values["descMinHeight"], "20px")

    if width == 1440:
        check("head height", values["head"]["h"], 88)
        check("kicker shown", values["kickerDisplay"] != "none", True)
        check("desc nowrap", values["descWhiteSpace"], "nowrap")
        check("dialog width", values["dialog"]["w"], 620)
        check("large dialog width", values["dialogLarge"]["w"], 760)
        if theme == "padiem-glass":
            if not (values["view"] and values["view"]["w"] > 0):
                problems.append(f"glass view width not positive: {values['view']!r}")
        else:
            check("view width", values["view"]["w"], 1000)
    else:
        check("kicker hidden on narrow", values["kickerDisplay"], "none")
        check("desc wraps on narrow", values["descWhiteSpace"], "normal")
        check("view width narrow", values["view"]["w"], 364)
        check("dialog is full-width sheet", values["dialog"]["w"], 390)
        check("dialog is full-height sheet", values["dialog"]["h"], 844)

    assert not problems, f"{theme}@{width}: " + "; ".join(problems) + f" ({values!r})"
