"""#9814 후속: 늦은 재그리기가 펼침·스크롤·미저장 선택을 풀지 않는지 본다.

원인(앞 세션 확인):
- conversation-model-options.js가 갱신 응답마다 option을 새로 만들어
  펼쳐진 드롭다운과 확장 라벨이 풀렸다 (#9660).
- 인증 갱신 때는 옵션 영역을 숨겨 열린 패널의 스크롤 위치를 잃었다 (#9548).
- 같은 계정·같은 권한의 재확인에서도 저장 안 한 생각 깊이가 기본값으로
  돌아갔다.
"""
from __future__ import annotations

import copy
import http.server
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright


def _poll_value(page, expression, wanted, timeout=10.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = page.evaluate(expression)
        if last == wanted:
            return last
        page.wait_for_timeout(100)
    raise AssertionError(f"{expression} == {wanted!r} 대기 시간 초과, 마지막 값: {last!r}")

STATIC = Path(__file__).resolve().parents[1] / "static"
MODELS = [
    {"ref": "fixture/first", "basis": "basis-a", "label": "시험 모델 하나 (공급자)",
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": 80, "input_max": 140},
    {"ref": "fixture/second", "basis": "basis-b", "label": "시험 모델 둘",
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": 80, "input_max": 140},
]
FULL_FIRST_LABEL = "시험 모델 하나 (공급자) (등급 기본)"


def options_payload(selection=None, input_default=80):
    models = copy.deepcopy(MODELS)
    for row in models:
        row["input_default"] = input_default
    return {
        "tier": "admin",
        "models": models,
        "administrator": True,
        "show_models": True,
        "grade_label": "관리자",
        "selection": selection or {
            "tier": "admin", "model": None, "basis": "basis-a",
            "depth": None, "input_chars": None,
        },
    }


class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def url():
    with http.server.ThreadingHTTPServer(("127.0.0.1", int(os.getenv("CGI_9814_PORT", "0"))), _Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
        finally:
            server.shutdown()
            worker.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


def _wire(page, state):
    def route_handler(route):
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if path == "/api/auth/status":
            return route.fulfill(json={
                "ready": True, "authenticated": True, "history_ready": True,
                "user": {"email": "admin@example.com", "name": "Admin"},
                "project_files_ready": False, "session_state": "signed_in",
            })
        if path == "/api/account/model-selection":
            return route.fulfill(json={
                "ok": True, "selection": {"tier": "admin"}, "restorable_tier": "admin",
            })
        if path == "/api/b66/admin/me":
            return route.fulfill(json={"ok": True, "admin": True, "state": "admin"})
        if path == "/api/admin/session":
            return route.fulfill(json={
                "ok": True, "authenticated": True, "role": "SUPER_ADMIN",
                "capabilities": {"admin_hub": True, "chat_admin": True},
            })
        if path == "/api/chat/conversation-options":
            if route.request.method == "PUT":
                state["puts"] += 1
                if state["delay_put_ms"]:
                    time.sleep(state["delay_put_ms"] / 1000)
                chosen = route.request.post_data_json or {}
                return route.fulfill(json=options_payload(selection=chosen))
            state["gets"] += 1
            payload = options_payload()
            if state["delay_next_get_ms"]:
                time.sleep(state["delay_next_get_ms"] / 1000)
                state["delay_next_get_ms"] = 0
                payload = options_payload(input_default=90)
            return route.fulfill(json=payload)
        if path.startswith("/api/"):
            return route.fulfill(json={
                "ok": True, "conversations": [], "list": [], "items": [],
                "providers": [], "credentials": [], "runs": [], "data": {},
            })
        return route.continue_()

    page.route("**/*", route_handler)


def _open_panel(browser, url, state):
    page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="ko-KR")
    page.on("pageerror", lambda err: (_ for _ in ()).throw(AssertionError(f"page error: {err}")))
    _wire(page, state)
    page.goto(url, wait_until="domcontentloaded")
    page.locator("#conversationModelOptions").wait_for(state="hidden", timeout=15000)
    page.locator(".model-pill").click(timeout=5000)
    panel = page.locator(".mode-presentation-panel:visible")
    assert panel.count() == 1
    page.locator("#conversationDepth").wait_for(state="visible", timeout=10000)
    page.wait_for_function(
        "document.querySelectorAll('#conversationModel option').length === 2", timeout=10000,
    )
    return page, panel


def _force_overflow(panel):
    panel.evaluate("""el => {
      el.querySelectorAll('.mode-option-list [data-mode-value]').forEach(b => {
        b.hidden = false; b.removeAttribute('hidden'); b.style.display = '';
      });
      const list = el.querySelector('.mode-option-list');
      if (list) list.hidden = false;
      el.style.maxHeight = '300px';
    }""")


def _auth_update(page, email="admin@example.com", storage=True):
    page.evaluate(
        """([email, storage]) => window.PadiemAuthSession.update({
          ready: true, authenticated: true,
          user: {email, name: "Admin"}, project_files_ready: storage,
        })""",
        [email, storage],
    )


def test_late_rerender_keeps_expanded_labels_focus_and_scroll(browser, url):
    state = {"gets": 0, "puts": 0, "delay_put_ms": 0, "delay_next_get_ms": 0}
    page, panel = _open_panel(browser, url, state)
    try:
        _force_overflow(panel)
        panel.evaluate("el => { el.scrollTop = el.scrollHeight; }")
        assert panel.evaluate("el => el.scrollTop") > 0
        page.locator("#conversationModel").focus()
        page.evaluate("window.__opt0 = document.querySelector('#conversationModel option')")
        first_text = page.evaluate("window.__opt0.textContent")
        assert FULL_FIRST_LABEL in first_text
        state["delay_next_get_ms"] = 800
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        _poll_value(page, "document.getElementById('conversationInputLength').value", "90")
        assert page.evaluate(
            "document.querySelector('#conversationModel option') === window.__opt0",
        )
        assert FULL_FIRST_LABEL in page.evaluate("window.__opt0.textContent")
        assert page.evaluate("document.activeElement.id") == "conversationModel"
        assert panel.evaluate("el => el.scrollTop") > 0
    finally:
        page.close()


def test_auth_recheck_same_identity_keeps_panel_scroll(browser, url):
    state = {"gets": 0, "puts": 0, "delay_put_ms": 0, "delay_next_get_ms": 0}
    page, panel = _open_panel(browser, url, state)
    try:
        _force_overflow(panel)
        panel.evaluate("el => { el.scrollTop = el.scrollHeight; }")
        assert panel.evaluate("el => el.scrollTop") > 0
        before = state["gets"]
        page.evaluate("""() => {
          window.__rootHiddenSeen = false;
          const root = document.getElementById('conversationModelOptions');
          const watch = () => {
            if (root.hidden) window.__rootHiddenSeen = true;
          };
          new MutationObserver(watch).observe(root, {attributes: true, attributeFilter: ['hidden']});
          watch();
        }""")
        state["delay_next_get_ms"] = 800
        _auth_update(page, storage=True)
        _poll_value(page, "document.getElementById('conversationInputLength').value", "90")
        assert state["gets"] > before
        assert not page.evaluate("window.__rootHiddenSeen"), (
            "인증 재확인 중 옵션 영역이 숨겨져 패널 스크롤 위치가 풀렸다")
        assert panel.evaluate("el => el.scrollTop") > 0
        assert page.locator("#conversationModelOptions").is_visible()
    finally:
        page.close()


def test_auth_recheck_same_identity_keeps_unsaved_depth(browser, url):
    state = {"gets": 0, "puts": 0, "delay_put_ms": 900, "delay_next_get_ms": 0}
    page, panel = _open_panel(browser, url, state)
    try:
        page.locator("#conversationDepth").select_option("deep")
        state["delay_next_get_ms"] = 800
        _auth_update(page, storage=True)
        _poll_value(page, "document.getElementById('conversationInputLength').value", "90")
        assert page.evaluate(
            "document.getElementById('conversationDepth').value") == "deep", (
            "같은 계정·같은 권한 재확인 뒤 저장 안 한 생각 깊이가 기본값으로 돌아갔다")
        state["delay_put_ms"] = 0
    finally:
        page.close()


def test_permission_change_resets_depth_to_default(browser, url):
    state = {"gets": 0, "puts": 0, "delay_put_ms": 0, "delay_next_get_ms": 0}
    page, panel = _open_panel(browser, url, state)
    try:
        page.locator("#conversationDepth").select_option("deep")
        _poll_value(page, "document.getElementById('conversationDepth').value", "deep")

        page.evaluate("window.dispatchEvent(new Event('padiem:tierchange'))")
        _poll_value(page, "document.getElementById('conversationDepth').value", "normal")

        page.locator("#conversationDepth").select_option("deep")
        _poll_value(page, "document.getElementById('conversationDepth').value", "deep")
        _auth_update(page, email="other@example.com", storage=True)
        _poll_value(page, "document.getElementById('conversationDepth').value", "normal")
    finally:
        page.close()
