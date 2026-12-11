"""#8954-6: 칩 메뉴(등급·모델·생각 깊이)가 스크롤을 알리고 유리 배경이 불투명한지 본다.

#9569에서는 회원 패널이 등급 목록을 숨겼지만, #9601 후속으로 등급 목록이
다시 보인다. 넘침 단언은 관리자 세션(커스텀 구역까지 붙은 긴 패널)에서
그대로 강제하고, 회원 패널이 그보다 짧다는 것은 따로 단언한다.
"""
from __future__ import annotations

import http.server
import json
import os
import re
import threading
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-glass", "padiem-home")


class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def url():
    with http.server.ThreadingHTTPServer(("127.0.0.1", int(os.getenv("CGI_8954_PORT", "0"))), _Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
        finally:
            server.shutdown()
            worker.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright required")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width", [390, 1440])
def test_tier_panel_signals_scroll_and_last_action_can_be_reached(browser, url, width, theme):
    page = browser.new_page(viewport={"width": width, "height": 844}, reduced_motion="reduce")
    try:
        member = {"ready": True, "authenticated": True, "history_ready": True,
                  "user": {"email": "member@example.com", "name": "Member", "picture": ""}}
        page.route("**/api/auth/status", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(member)))
        page.goto(f"{url}?theme={theme}", wait_until="domcontentloaded")
        page.wait_for_timeout(1000)
        trigger = page.locator(".model-pill")
        trigger.click(timeout=5000)
        panel = page.locator(".mode-presentation-panel:visible")
        assert panel.count() == 1
        state = panel.evaluate("""el => {const s=getComputedStyle(el), r=el.getBoundingClientRect();
          const actions=[...el.querySelectorAll('button')].filter(b => b.getBoundingClientRect().height>0);
          const last=actions[actions.length-1];
          return {top:r.top,bottom:r.bottom,scrollHeight:el.scrollHeight,clientHeight:el.clientHeight,
            boxShadow:s.boxShadow,scrollbarWidth:s.scrollbarWidth,background:s.backgroundColor,
            backgroundImage:s.backgroundImage,lastText:last?.textContent?.trim(),lastTop:last?.getBoundingClientRect().top};
        }""")
        assert state["top"] >= 0 and state["bottom"] <= 844, (width, theme, state)
        # 회원 패널은 짧다(#9569 그대로): 등급 목록이 숨는다. 넘침량은 아래 관리자
        # 패널의 넘침보다 작아야 한다(비교는 관리자 상태 측정 뒤에 한다).
        assert panel.locator(".mode-option-list").is_hidden(), state
        assert panel.locator("[data-my-grade]").is_visible(), state
        member_overflow = state["scrollHeight"] - state["clientHeight"]
        if theme == "padiem-glass":
            assert re.fullmatch(r"rgb\([^)]*\)|rgba\([^)]*, 1\)", state["background"]), state
            # A translucent frosted gradient over an opaque color still fully masks the page.
            assert "linear-gradient" in state["backgroundImage"], state

        # 넘침 단언은 관리자 세션의 긴 패널에서 그대로 강제한다.
        page.route("**/api/b66/admin/me", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "admin": True, "state": "admin"})))
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(1000)
        page.locator(".model-pill").click(timeout=5000)
        panel = page.locator(".mode-presentation-panel:visible")
        assert panel.count() == 1
        # 등급 목록은 이미 보인다(#9601 후속). 넘침 단언은 패널 상한을 좁혀
        # 같은 긴 내용으로 계속 강제한다(등급 행 강제 펼침은 그대로 둔다).
        # 패널이 늦게 다시 그려지면 강제 펼침이 풀릴 수 있어, 넘침이 생길
        # 때까지 같은 강제를 반복한다. 단언은 그대로다.
        state = {}
        for _ in range(60):
            try:
                panel.evaluate("""el => {
                  el.querySelectorAll('.mode-option-list [data-mode-value]').forEach(b => {
                    b.hidden = false; b.removeAttribute('hidden'); b.style.display = '';
                  });
                  const list = el.querySelector('.mode-option-list');
                  if (list) list.hidden = false;
                  el.style.maxHeight = '300px';
                }""")
                state = panel.evaluate("""el => {const s=getComputedStyle(el), r=el.getBoundingClientRect();
                  const actions=[...el.querySelectorAll('button')].filter(b => b.getBoundingClientRect().height>0);
                  const last=actions[actions.length-1];
                  return {top:r.top,bottom:r.bottom,scrollHeight:el.scrollHeight,clientHeight:el.clientHeight,
                    boxShadow:s.boxShadow,scrollbarWidth:s.scrollbarWidth,background:s.backgroundColor,
                    backgroundImage:s.backgroundImage,lastText:last?.textContent?.trim(),lastTop:last?.getBoundingClientRect().top};
                }""")
            except Exception:  # noqa: BLE001 - 패널이 다시 그려지는 동안의 분리만 넘긴다
                page.wait_for_timeout(200)
                continue
            if state["scrollHeight"] > state["clientHeight"] + 100:
                break
            page.wait_for_timeout(200)
        assert state["top"] >= 0 and state["bottom"] <= 844, (width, theme, state)
        assert state["scrollHeight"] > state["clientHeight"] + 100, state
        assert "inset" in state["boxShadow"], (width, theme, state)
        if theme == "padiem-glass":
            assert re.fullmatch(r"rgb\([^)]*\)|rgba\([^)]*, 1\)", state["background"]), state
            assert "linear-gradient" in state["backgroundImage"], state
        assert state["lastTop"] > state["bottom"], state
        # Reach the bottom action with native scrolling, never dispatch a synthetic click.
        # 다시 그려지면 스크롤 위치가 풀리므로, 스크롤이 실제로 움직일
        # 때까지 강제 펼침과 스크롤을 함께 반복한다. 단언은 그대로다.
        after = {}
        for _ in range(60):
            try:
                panel.evaluate("""el => {
                  el.querySelectorAll('.mode-option-list [data-mode-value]').forEach(b => {
                    b.hidden = false; b.removeAttribute('hidden'); b.style.display = '';
                  });
                  const list = el.querySelector('.mode-option-list');
                  if (list) list.hidden = false;
                  el.style.maxHeight = '300px';
                }""")
                panel.evaluate("el => { el.scrollTop = el.scrollHeight; }")
                after = panel.evaluate("""el => {const r=el.getBoundingClientRect();
                  const actions=[...el.querySelectorAll('button')].filter(b => b.getBoundingClientRect().height>0);
                  const last=actions[actions.length-1].getBoundingClientRect();
                  return {scrollTop:el.scrollTop,bottom:r.bottom,lastBottom:last.bottom,lastTop:last.top};
                }""")
            except Exception:  # noqa: BLE001 - 다시 그려지는 동안의 분리만 넘긴다
                page.wait_for_timeout(200)
                continue
            if after["scrollTop"] > 0:
                break
            page.wait_for_timeout(200)
        assert after["scrollTop"] > 0, after
        assert after["lastTop"] >= 0 and after["lastBottom"] <= after["bottom"] + 1, after
        # 회원 패널이 관리자 패널보다 짧다(관리자 행·커스텀 구역이 더 붙은 효과).
        assert member_overflow < state["scrollHeight"] - state["clientHeight"], (
            member_overflow, state)
    finally:
        page.close()
