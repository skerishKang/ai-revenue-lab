"""#9566 PR7: 의견 보내기 창 공통 틀 계산값 시험.

창 틀(.tool-dialog)·밑줄 탭·주요 단추(.tool-primary)는 공통 틀(tool-frame.css)
클래스가 공급한다. 작은 창 620px에서 두 탭의 창 크기가 같고, 보내기 단추는
채워진 주요 단추이며 내용이 없으면 비활성으로 보이고, 내 의견 목록에는 내부
식별자가 없다. 보내기·목록·답글 동작은 기존 시험이 지킨다.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
WIDTHS = ((1440, 900), (390, 844))
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "Verifier", "email": "verify@example.local",
             "id": "usr_fixture", "picture": None},
    "member_grade": "free", "history_ready": True,
    "project_files_ready": True, "shared_login_enabled": True,
    "shared_session_present": True, "session_state": "signed_in",
}


def _item(index, **values):
    row = {
        "id": "fb_" + chr(ord("a") + index) * 32,
        "body": "fixture feedback body",
        "status": "new",
        "created_at": "2026-12-10T01:00:00Z",
        "updated_at": "2026-12-10T01:00:00Z",
        "screen": None, "sender_label": "", "sender_display": "",
        "is_ai_tester": False, "sender_intro": None, "replies": [],
        "unread_ops_replies": 0, "fixed_version": 0, "unread_fixed": False,
        "news": None,
    }
    row.update(values)
    return row


OWN = [
    _item(0, body="검색 결과가 너무 느려요\n가끔 오래 걸립니다.",
          replies=[{"id": "r1", "side": "ops", "body": "확인 중입니다.",
                    "created_at": "2026-12-10T02:00:00Z"}]),
    _item(1, body="모바일에서 글자 크기가 작아요", status="reviewing"),
    _item(2, body="보내기 단추가 헷갈립니다", status="fixed", fixed_version=1,
          unread_fixed=True,
          news={"number": 42, "kind": "fixed", "title": "의견 창 단추를 고쳤습니다"}),
]

FEEDBACK_BODY = {
    "ok": True, "feedback": OWN, "next_cursor": None,
    "unread_fixed_count": 1, "unread_ops_replies_count": 0,
    "limits": {"body_chars": 4000, "daily_submissions": 10, "reply_chars": 4000},
}


def _rgb(value):
    parts = [p.strip() for p in value.replace("rgba(", "").replace("rgb(", "").rstrip(")").split(",")]
    nums = [float(p) for p in parts[:3]]
    alpha = float(parts[3]) if len(parts) > 3 else 1.0
    return nums, alpha


def _contrast(fg, bg):
    def lum(value):
        rgb, _alpha = _rgb(value)

        def channel(v):
            v = v / 255.0
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

        return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2])

    hi, lo = sorted((lum(fg), lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


READ_JS = r"""() => {
  const probeRgb = (expr) => {
    const probe = document.createElement("span");
    probe.style.color = expr;
    probe.style.display = "none";
    document.body.appendChild(probe);
    const value = getComputedStyle(probe).color;
    probe.remove();
    return value;
  };
  const rect = (el) => { const r = el.getBoundingClientRect(); return {left: r.left, right: r.right, width: r.width, height: r.height}; };
  const dialog = document.getElementById("feedbackDialog");
  const submit = document.getElementById("feedbackSubmit");
  const foot = document.getElementById("feedbackFoot");
  const submitStyle = getComputedStyle(submit);
  const tabRead = (id) => { const el = document.getElementById(id); const s = getComputedStyle(el);
    return {toolTab: el.classList.contains("tool-tab"), selected: el.getAttribute("aria-selected"),
      color: s.color, weight: s.fontWeight, background: s.backgroundColor, rect: rect(el)}; };
  const head = dialog.querySelector(".tool-dialog-head");
  const refresh = document.getElementById("feedbackOwnRefresh");
  const ownPanel = document.getElementById("feedbackOwnPanel");
  const ownList = document.getElementById("feedbackOwnList");
  const count = document.querySelector("#feedbackOwnList .feedback-reply-count");
  return {
    hasToolDialog: dialog.classList.contains("tool-dialog"),
    dialogRect: rect(dialog),
    submit: {toolPrimary: submit.classList.contains("tool-primary"), disabled: submit.disabled,
      ariaDisabled: submit.getAttribute("aria-disabled"), background: submitStyle.backgroundColor,
      color: submitStyle.color, rect: rect(submit), footVisible: !foot.hidden,
      footRect: rect(foot)},
    composeTab: tabRead("feedbackComposeTab"),
    ownTab: tabRead("feedbackOwnTab"),
    accentVar: probeRgb("var(--accent)"),
    accentSoftVar: probeRgb("var(--accent-soft)"),
    accentContrastVar: probeRgb("var(--accent-contrast)"),
    strongVar: probeRgb("var(--accent-strong)"),
    refreshInHead: head.contains(refresh),
    refreshInOwnPanel: ownPanel.contains(refresh),
    refreshHasSvg: refresh.querySelector("svg") !== null,
    ownHasFbId: /fb_[a-f0-9]{32}/.test(ownList.textContent),
    ownItems: document.querySelectorAll("#feedbackOwnList .feedback-item").length,
    ownReplyCountText: count ? count.textContent : null,
    overflowX: document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
  };
}"""


class _StaticHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):  # noqa: D102
        pass


@pytest.fixture(scope="module")
def base():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("playwright not installed")
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as launched:
            yield launched


def _route(request):
    url = request.request.url
    if "127.0.0.1" not in url:
        request.abort()
        return
    if "/api/auth/status" in url:
        body = SIGNED_IN
    elif "/api/admin/session" in url:
        body = {"authenticated": True, "role": "user", "site_feedback_sites": [],
                "capabilities": {"chat_admin": False, "claw_admin": False,
                                 "b66_platform_admin": False, "b66_customer_admin": False,
                                 "site_feedback_admin": False}}
    elif "/api/chat/feedback" in url and request.request.method == "GET":
        body = FEEDBACK_BODY
    elif "/api/chat/feedback" in url and request.request.method == "POST":
        request.fulfill(status=201, content_type="application/json",
                        body=json.dumps({"ok": True, "feedback": _item(3)}))
        return
    elif "/api/" in url:
        request.fulfill(status=404, content_type="application/json",
                        body=json.dumps({"ok": False}))
        return
    else:
        request.continue_()
        return
    request.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _open_feedback(page, base_url, theme):
    page.goto(f"{base_url}/index.html?theme={theme}", wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
    page.wait_for_selector(
        ".sidebar-account[data-account-state='signed_in']", timeout=15000)
    page.evaluate("() => document.getElementById('feedbackButton').click()")
    page.wait_for_selector("#feedbackDialog[open]", state="visible", timeout=15000)
    page.evaluate("async () => { await document.fonts.ready; }")
    page.wait_for_timeout(500)
    page.evaluate(
        "() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d)))")


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width,height", WIDTHS)
def test_feedback_frame_computed(browser, base, theme, width, height):
    page = browser.new_page(viewport={"width": width, "height": height},
                            reduced_motion="reduce")
    page.route("**/*", _route)
    try:
        _open_feedback(page, base, theme)
        seen = page.evaluate(READ_JS)
        assert seen["hasToolDialog"], seen
        if width <= 920:
            assert seen["dialogRect"]["width"] == width, seen
            assert seen["dialogRect"]["height"] == height, seen
        else:
            assert seen["dialogRect"]["width"] == 620, seen
        submit = seen["submit"]
        assert submit["toolPrimary"], seen
        assert submit["footVisible"], seen
        assert submit["rect"]["height"] >= 44, seen
        gap = submit["footRect"]["right"] - submit["rect"]["right"]
        assert 20 <= gap <= 30, seen
        # 내용이 없으면 비활성 표식 + 연한 채움, 있으면 채워진 주요 단추.
        assert submit["ariaDisabled"] == "true", seen
        assert submit["background"] == seen["accentSoftVar"], seen
        page.locator("#feedbackBody").fill("fixture feedback text")
        filled = page.evaluate(READ_JS)
        assert filled["submit"]["ariaDisabled"] == "false", filled
        assert filled["submit"]["disabled"] is False, filled
        assert filled["submit"]["background"] == filled["accentVar"], filled
        assert filled["submit"]["color"] == filled["accentContrastVar"], filled
        assert _contrast(filled["submit"]["color"], filled["submit"]["background"]) >= 4.5, filled
        # 아래 줄 주요 단추가 양식을 실제로 보낸다(form="feedbackForm").
        page.locator("#feedbackSubmit").click()
        page.wait_for_function(
            "() => document.getElementById('feedbackStatus').textContent.includes('접수되었습니다')",
            timeout=15000)
        compose_rect = filled["dialogRect"]
        page.locator("#feedbackBody").fill("")
        assert filled["composeTab"]["toolTab"] and filled["ownTab"]["toolTab"], filled
        assert filled["composeTab"]["rect"]["height"] >= 44, filled
        assert filled["ownTab"]["rect"]["height"] >= 44, filled
        assert filled["composeTab"]["selected"] == "true", filled
        assert filled["composeTab"]["color"] == filled["strongVar"], filled
        assert filled["composeTab"]["background"] == "rgba(0, 0, 0, 0)", filled
        assert filled["ownTab"]["selected"] == "false", filled
        assert filled["ownTab"]["color"] != filled["strongVar"], filled
        assert filled["refreshInHead"] and not filled["refreshInOwnPanel"], filled
        assert filled["refreshHasSvg"], filled
        assert filled["overflowX"], filled

        page.locator("#feedbackOwnTab").click()
        page.wait_for_function(
            "() => document.querySelectorAll('#feedbackOwnList .feedback-item').length >= 3",
            timeout=15000)
        page.wait_for_timeout(500)
        own = page.evaluate(READ_JS)
        assert own["ownItems"] >= 3, own
        assert own["ownHasFbId"] is False, own
        assert own["ownReplyCountText"] and "답글" in own["ownReplyCountText"], own
        assert own["ownTab"]["selected"] == "true", own
        assert own["ownTab"]["color"] == own["strongVar"], own
        assert own["composeTab"]["selected"] == "false", own
        assert own["submit"]["footVisible"] is False, own
        # 두 탭의 창 크기가 같다.
        assert abs(own["dialogRect"]["width"] - compose_rect["width"]) <= 1, (own, compose_rect)
        assert abs(own["dialogRect"]["height"] - compose_rect["height"]) <= 1, (own, compose_rect)
        assert own["overflowX"], own
    finally:
        page.close()
