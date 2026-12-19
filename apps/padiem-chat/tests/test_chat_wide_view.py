"""전체로 보기(chat-wide-view) — 카드와 입력창 정렬 + 넓은 보기 상태.

대표 결정(2026-12-13): 넓은 보기를 끄면 카드·입력창 좌표는 main과 같고,
켬에서는 입력창 가운데와 양쪽 끝이 카드 안쪽 글 영역(유리 테마는 안쪽
14px 경계)과 맞는다. 전체로 보기에서는 사이드바 오른쪽
전부를 대화 카드가 쓴다. 글 줄은 지금 폭을 지키고 표·코드·카드·출처는
카드 폭까지 넓어진다. 유리 테마의 사진 면은 전체로 보기에서 감춘다.
390px에서는 단추를 숨기고, 입력창 좌표는 main과 같게 둔다.

브라우저 시험은 Playwright가 있는 환경에서만 돈다(test_9770과 같은 방식).
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright  # noqa: E402
except ImportError:  # UI lanes without a browser still collect these tests.
    sync_playwright = None

pytestmark = pytest.mark.skipif(
    sync_playwright is None,
    reason="playwright is not installed in this lane",
)

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ["padiem-home", "light", "dark", "cinematic", "padiem-glass"]
RAIL = 252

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
  const answer = (body, status) => Promise.resolve(new Response(JSON.stringify(body), {
    status, statusText: 'OK', headers: { 'content-type': 'application/json' },
  }));
  const offline = () => Promise.resolve(new Response('{"ok":false}', {
    status: 404, statusText: 'Not Found', headers: { 'content-type': 'application/json' },
  }));
  window.fetch = (input, init) => {
    const url = String(typeof input === 'string' ? input : (input && input.url) || '');
    if (!url.includes('/api/')) return realFetch ? realFetch(input, init) : offline();
    if (url.includes('/api/auth/status')) return answer(__AUTH__, 200);
    return offline();
  };
})();
""".replace("__AUTH__", json.dumps(GUEST_STATUS))

FILL_JS = """() => {
  const shell = document.querySelector('.app-shell');
  shell.dataset.state = 'chat';
  const empty = document.getElementById('emptyState');
  if (empty) empty.style.display = 'none';
  const list = document.getElementById('messageList');
  if (!list) return { list: false };
  list.hidden = false;
  const user = document.getElementById('userMessageTemplate').content.firstElementChild.cloneNode(true);
  const bubble = user.querySelector('.message-bubble');
  if (bubble) bubble.textContent = '안녕하세요, 오늘 일정을 요약해 주세요.';
  list.appendChild(user);
  const assistant = document.getElementById('assistantMessageTemplate').content.firstElementChild.cloneNode(true);
  const content = assistant.querySelector('.assistant-content');
  if (content) {
    content.textContent = '네, 오늘 일정은 세 가지입니다.';
    const prose = document.createElement('p');
    prose.className = 'rich-response-paragraph';
    prose.textContent = '넓은 보기에서도 이 줄은 지금 폭을 지킵니다. 아주 긴 문장으로 줄바꿈이 실제로 일어나는지 확인합니다.';
    content.appendChild(prose);
    const code = document.createElement('div');
    code.className = 'rich-code-block';
    code.innerHTML = '<pre>print("wide")</pre>';
    content.appendChild(code);
    const table = document.createElement('div');
    table.className = 'rich-table-block';
    table.innerHTML = '<table><tr><td>표</td></tr></table>';
    content.appendChild(table);
  }
  list.appendChild(assistant);
  return { ready: true };
}"""

MEASURE_JS = """() => {
  const geo = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x, w: r.width, right: r.right };
  };
  const panel = document.querySelector('.main-panel');
  const before = panel ? getComputedStyle(panel, '::before') : null;
  const toggle = document.getElementById('chatWideToggle');
  return {
    vw: window.innerWidth,
    wide: document.querySelector('.app-shell').classList.contains('chat-wide-view'),
    conv: geo('.conversation'),
    wrap: geo('.composer-wrap'),
    content: geo('.assistant-content'),
    prose: geo('.rich-response-paragraph'),
    proseCapInline: (() => {
      const el = document.querySelector('.rich-response-paragraph');
      return el ? getComputedStyle(el).maxInlineSize : null;
    })(),
    proseCapWidth: (() => {
      const el = document.querySelector('.rich-response-paragraph');
      return el ? getComputedStyle(el).maxWidth : null;
    })(),
    code: geo('.rich-code-block'),
    table: geo('.rich-table-block'),
    portraitDisplay: before ? before.display : null,
    toggleDisplay: toggle ? getComputedStyle(toggle).display : null,
    togglePressed: toggle ? toggle.getAttribute('aria-pressed') : null,
    toggleLabel: toggle ? toggle.getAttribute('aria-label') : null,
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


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch(headless=True)
        yield instance
        instance.close()


SETTLE_JS = """async (timeoutMs) => {
  const deadline = performance.now() + timeoutMs;
  const selectors = [".app-shell", ".main-panel", ".conversation", ".composer-wrap"];
  const nextFrame = () => new Promise((resolve) => requestAnimationFrame(resolve));
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
  const elements = () => selectors.map((selector) => document.querySelector(selector));
  const boxes = () => {
    const values = [];
    for (const el of elements()) {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      values.push([r.x, r.y, r.width, r.height]);
    }
    return JSON.stringify(values);
  };
  const moving = () => {
    const targets = elements();
    return document.getAnimations().filter((animation) => {
      const effect = animation.effect;
      if (!effect || !targets.includes(effect.target)) return false;
      if (animation.playState === "finished" || animation.playState === "idle") return false;
      return effect.getComputedTiming().iterations !== Infinity;
    });
  };
  const fail = (what) => {
    throw new Error(`chat_wide_view_layout_not_settled within ${timeoutMs}ms (${what}): ${boxes()}`);
  };
  if (!window.__padiemFontsSettled) {
    await Promise.race([document.fonts.ready, sleep(timeoutMs)]);
    if (document.fonts.status !== "loaded") fail("fonts");
    window.__padiemFontsSettled = true;
  }
  while (performance.now() < deadline) {
    const pending = moving();
    if (pending.length > 0) {
      await Promise.race([
        Promise.all(pending.map((animation) => animation.finished.catch(() => {}))),
        sleep(deadline - performance.now()),
      ]);
      continue;
    }
    const before = boxes();
    if (before === null) fail("missing measured element");
    await nextFrame();
    await nextFrame();
    if (moving().length > 0 || boxes() !== before) continue;
    return true;
  }
  fail("timeout");
}"""


def _settle(page, timeout_ms=5000):
    """Wait for running transitions on the measured boxes and two still frames."""
    page.evaluate(SETTLE_JS, timeout_ms)


def _open(browser, site, theme, width, collapsed=False):
    context = browser.new_context(viewport={"width": width, "height": 900})
    page = context.new_page()
    page.add_init_script(FETCH_STUB)
    page.goto(f"{site}?theme={theme}", wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    assert page.evaluate(FILL_JS) == {"ready": True}
    if collapsed:
        page.evaluate("document.querySelector('.app-shell').classList.add('sidebar-collapsed')")
    _settle(page)
    return context, page


def _inner_inset(theme, width):
    return 14 if theme == "padiem-glass" and width >= 921 else 0


def _aligned(data, inner_inset=0):
    conv = data["conv"]
    wrap = data["wrap"]
    conv_center = conv["x"] + conv["w"] / 2
    wrap_center = wrap["x"] + wrap["w"] / 2
    return (
        abs(wrap_center - conv_center) <= 2
        and abs(wrap["x"] - (conv["x"] + inner_inset)) <= 2
        and abs(wrap["right"] - (conv["right"] - inner_inset)) <= 2
    )


# 넓은 보기 끔(main과 같은 평소 화면)의 카드·입력창 좌표. 값은
# ((카드 x, 카드 w), (입력창 x, 입력창 w))이고, main(origin/main)에서
# 브라우저로 잰 값을 출처로 둔다.
MAIN_PLACE = {
    ("padiem-home", 1280, False): ((306.0, 920.0), (336.0, 860.0)),
    ("padiem-home", 1280, True): ((180.0, 920.0), (180.0, 920.0)),
    ("padiem-home", 1440, False): ((260.0, 920.0), (290.0, 860.0)),
    ("padiem-home", 1440, True): ((260.0, 920.0), (260.0, 920.0)),
    ("padiem-home", 1920, False): ((500.0, 920.0), (530.0, 860.0)),
    ("padiem-home", 1920, True): ((500.0, 920.0), (500.0, 920.0)),
    ("light", 1280, False): ((306.0, 920.0), (336.0, 860.0)),
    ("light", 1280, True): ((180.0, 920.0), (180.0, 920.0)),
    ("light", 1440, False): ((260.0, 920.0), (290.0, 860.0)),
    ("light", 1440, True): ((260.0, 920.0), (260.0, 920.0)),
    ("light", 1920, False): ((500.0, 920.0), (530.0, 860.0)),
    ("light", 1920, True): ((500.0, 920.0), (500.0, 920.0)),
    ("dark", 1280, False): ((306.0, 920.0), (336.0, 860.0)),
    ("dark", 1280, True): ((180.0, 920.0), (180.0, 920.0)),
    ("dark", 1440, False): ((260.0, 920.0), (290.0, 860.0)),
    ("dark", 1440, True): ((260.0, 920.0), (260.0, 920.0)),
    ("dark", 1920, False): ((500.0, 920.0), (530.0, 860.0)),
    ("dark", 1920, True): ((500.0, 920.0), (500.0, 920.0)),
    ("cinematic", 1280, False): ((306.0, 920.0), (336.0, 860.0)),
    ("cinematic", 1280, True): ((180.0, 920.0), (180.0, 920.0)),
    ("cinematic", 1440, False): ((260.0, 920.0), (290.0, 860.0)),
    ("cinematic", 1440, True): ((260.0, 920.0), (260.0, 920.0)),
    ("cinematic", 1920, False): ((500.0, 920.0), (530.0, 860.0)),
    ("cinematic", 1920, True): ((500.0, 920.0), (500.0, 920.0)),
    ("padiem-glass", 1280, False): ((276.0, 600.0), (290.0, 572.0)),
    ("padiem-glass", 1280, True): ((24.0, 1000.0), (180.0, 920.0)),
    ("padiem-glass", 1440, False): ((309.6, 621.6), (323.6, 593.6)),
    ("padiem-glass", 1440, True): ((57.6, 1000.0), (260.0, 920.0)),
    ("padiem-glass", 1920, False): ((324.0, 960.0), (338.0, 932.0)),
    ("padiem-glass", 1920, True): ((72.0, 1000.0), (500.0, 920.0)),
}


def _assert_main_place(data, theme, width, collapsed):
    (conv_x, conv_w), (wrap_x, wrap_w) = MAIN_PLACE[(theme, width, collapsed)]
    assert abs(data["conv"]["x"] - conv_x) <= 1, (theme, width, collapsed, data["conv"], data["wrap"])
    assert abs(data["conv"]["w"] - conv_w) <= 1, (theme, width, collapsed, data["conv"], data["wrap"])
    assert abs(data["wrap"]["x"] - wrap_x) <= 1, (theme, width, collapsed, data["conv"], data["wrap"])
    assert abs(data["wrap"]["w"] - wrap_w) <= 1, (theme, width, collapsed, data["conv"], data["wrap"])


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width", [1280, 1440, 1920])
@pytest.mark.parametrize("collapsed", [False, True], ids=["expanded", "collapsed"])
def test_card_and_composer_keep_the_main_place_when_wide_view_is_off(browser, site, theme, width, collapsed):
    context, page = _open(browser, site, theme, width, collapsed)
    data = page.evaluate(MEASURE_JS)
    context.close()
    _assert_main_place(data, theme, width, collapsed)


@pytest.mark.parametrize("theme", THEMES)
def test_composer_keeps_the_main_place_at_390(browser, site, theme):
    context, page = _open(browser, site, theme, 390)
    data = page.evaluate(MEASURE_JS)
    context.close()
    # 390px에서는 카드와 맞추지 않고 main 입력창 좌표(x=14, w=362)를 쓴다.
    assert abs(data["wrap"]["x"] - 14) <= 1, (theme, data["conv"], data["wrap"])
    assert abs(data["wrap"]["w"] - 362) <= 1, (theme, data["conv"], data["wrap"])


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width", [1280, 1440, 1920])
@pytest.mark.parametrize("collapsed", [False, True], ids=["expanded", "collapsed"])
def test_wide_view_widens_card_and_composer_together(browser, site, theme, width, collapsed):
    context, page = _open(browser, site, theme, width, collapsed)
    before = page.evaluate(MEASURE_JS)
    page.click("#chatWideToggle")
    page.wait_for_function(
        "document.querySelector('.app-shell').classList.contains('chat-wide-view')",
        timeout=10000,
    )
    _settle(page)
    data = page.evaluate(MEASURE_JS)
    context.close()
    rail = 0 if collapsed else RAIL
    expected = (width - rail - 48) if theme == "padiem-glass" else (width - rail - 64)
    assert data["wide"] is True
    assert abs(data["conv"]["w"] - expected) <= 2, (theme, width, collapsed, data["conv"], expected)
    assert _aligned(data, _inner_inset(theme, width)), (
        theme, width, collapsed, data["conv"], data["wrap"]
    )
    assert data["conv"]["x"] >= rail, (theme, width, collapsed, data["conv"])
    assert data["conv"]["right"] <= width - 16, (theme, width, collapsed, data["conv"])
    if theme == "padiem-glass":
        assert data["portraitDisplay"] == "none", data["portraitDisplay"]
        assert before["portraitDisplay"] != "none", before["portraitDisplay"]
        # 유리 산문 상한(76ch)은 넓은 보기 전과 같고, 줄은 본문 열 안에 머문다.
        assert data["proseCapInline"] == before["proseCapInline"], (before["proseCapInline"], data["proseCapInline"])
        assert data["proseCapWidth"] == before["proseCapWidth"], (before["proseCapWidth"], data["proseCapWidth"])
        assert data["prose"]["w"] <= data["content"]["w"] + 2, data
    else:
        assert before["portraitDisplay"] != "none"
    if width == 1440:
        assert data["conv"]["w"] > before["conv"]["w"], (before["conv"], data["conv"])
        # 넓어진 블록은 산문 폭보다 넓고 본문 열 폭과 같다.
        assert abs(data["code"]["w"] - data["content"]["w"]) <= 2, data
        assert abs(data["table"]["w"] - data["content"]["w"]) <= 2, data
        if theme != "padiem-glass":
            assert abs(data["prose"]["w"] - 770) <= 2, data["prose"]
            assert data["code"]["w"] > data["prose"]["w"] + 50, data


def test_wide_state_stays_in_memory_and_toggles_by_keyboard(browser, site):
    context, page = _open(browser, site, "light", 1440)
    page.click("#chatWideToggle")
    _settle(page)
    data = page.evaluate(MEASURE_JS)
    assert data["wide"] is True and data["togglePressed"] == "true"
    assert data["toggleLabel"] == "원래 크기로", data["toggleLabel"]

    page.reload(wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    assert page.evaluate(FILL_JS) == {"ready": True}
    _settle(page)
    data = page.evaluate(MEASURE_JS)
    assert data["wide"] is False, data
    _assert_main_place(data, "light", 1440, False)

    page.focus("#chatWideToggle")
    page.keyboard.press("Enter")
    _settle(page)
    data = page.evaluate(MEASURE_JS)
    assert data["wide"] is True, data

    page.keyboard.press("Enter")
    _settle(page)
    data = page.evaluate(MEASURE_JS)
    context.close()
    assert data["wide"] is False
    assert data["togglePressed"] == "false"
    assert data["toggleLabel"] == "전체로 보기", data["toggleLabel"]


@pytest.mark.parametrize("theme", ["light", "padiem-glass"])
def test_390_hides_the_toggle_and_never_applies_wide(browser, site, theme):
    context, page = _open(browser, site, theme, 1440)
    page.click("#chatWideToggle")
    page.wait_for_function(
        "document.querySelector('.app-shell').classList.contains('chat-wide-view')",
        timeout=10000,
    )
    page.set_viewport_size({"width": 390, "height": 844})
    _settle(page)
    data = page.evaluate(MEASURE_JS)
    context.close()
    assert data["toggleDisplay"] == "none", data["toggleDisplay"]
    assert data["wide"] is False


def test_toggle_only_shows_in_the_chat_state(browser, site):
    context, page = _open(browser, site, "light", 1440)
    shown = page.evaluate(MEASURE_JS)["toggleDisplay"]
    page.evaluate("document.querySelector('.app-shell').dataset.state = 'home'")
    _settle(page)
    hidden = page.evaluate(MEASURE_JS)["toggleDisplay"]
    context.close()
    assert shown != "none"
    assert hidden == "none"
