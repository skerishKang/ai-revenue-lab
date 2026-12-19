"""Shared browser harness for the 2026-12-20 design-round checks.

One static route table serves the five themes with the same deterministic
status/outputs/conversation fixtures. Tests that need a failing endpoint pass
``abort_prefixes``; tests that need a visible feedback notice pass ``feedback``.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "static"
ORIGIN = "http://design-round.invalid"
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")

MEMBER = {
    "ready": True, "authenticated": True, "history_ready": True,
    "member_grade": "free",
    "user": {"email": "qa@padiem.local", "name": "QA", "picture": ""},
    "session_state": "active", "shared_login_enabled": False,
    "shared_session_present": False, "status_reachable": True,
    "project_files_ready": True, "model_requires_session": False,
    "methods": {"password": True, "google": True},
}
GUEST = {
    "ready": True, "authenticated": False, "history_ready": True,
    "user": None, "session_state": "guest", "status_reachable": True,
    "methods": {"password": True, "google": True},
}


def open_browser():
    return sync_playwright().start()


def open_page(browser, theme="light", *, width=1440, height=900, guest=False,
              feedback=None, abort_prefixes=()):
    context = browser.new_context(
        viewport={"width": width, "height": height},
        locale="ko-KR",
        reduced_motion="reduce",
    )
    page = context.new_page()
    page.set_default_timeout(8000)
    status = GUEST if guest else MEMBER
    aborts = tuple(abort_prefixes)

    def route_request(route):
        url = urlsplit(route.request.url)
        path = url.path
        if url.netloc != "design-round.invalid" or route.request.resource_type == "media":
            return route.abort()
        if any(path.startswith(prefix) for prefix in aborts):
            return route.abort()
        if path == "/api/auth/status":
            return route.fulfill(json=status)
        if path == "/api/chat/feedback" and route.request.method == "GET":
            payload = {"ok": True, "feedback": [], "unread_fixed_count": 0}
            if feedback:
                payload.update(feedback)
            return route.fulfill(json=payload)
        if path == "/api/outputs":
            return route.fulfill(json={
                "ok": True,
                "outputs": [{"id": "out-1", "title": "저장한 답변 제목 예시", "content": "본문"}],
            })
        if path == "/api/conversations":
            if "trashed=1" in url.query:
                return route.fulfill(json={
                    "ok": True,
                    "conversations": [{"id": "trash-1", "title": "휴가 계획 대화 제목"}],
                })
            return route.fulfill(json={
                "ok": True,
                "conversations": [{"id": "conv-1", "title": "일반 대화 제목"}],
            })
        if path == "/api/b66/admin/me":
            return route.fulfill(json={"ok": True, "admin": False, "state": "not_admin"})
        if path == "/health":
            return route.fulfill(json={"ok": True, "sha": "design-round"})
        if path.startswith("/api/"):
            return route.fulfill(status=404, json={"ok": False})
        asset = STATIC / path.lstrip("/")
        if asset.is_file():
            return route.fulfill(path=str(asset))
        return route.abort()

    page.route("**/*", route_request)
    page.goto(f"{ORIGIN}/index.html?theme={theme}", wait_until="domcontentloaded")
    return page


def close_page(page):
    page.context.close()
