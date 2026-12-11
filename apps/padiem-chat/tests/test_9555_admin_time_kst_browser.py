"""#9555 — 관리자 화면 시각은 한국 시간(Asia/Seoul)으로 보인다 (실제 브라우저).

서버가 주는 UTC 시각("2026-12-11T00:21:00Z", 공백 형식 "2026-12-11 00:21:00")을
그대로 찍으면 9시간 늦게 보인다. 브라우저 시간대를 UTC로 두고 돌려서 기기
시간대에 기대지 않는지까지 확인한다. 날짜 경계(15:30 UTC → 다음 날 00:30 KST)
포함. 표기 형식은 종전과 같다("2026. 12. 11. 09:21").
"""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
ADMIN_SESSION = {"ok": True, "authenticated": True, "role": "ADMIN",
                 "capabilities": {"admin_hub": True, "chat_admin": True}}


def _item(item_id, created_at):
    return {"id": item_id, "body": "시각 확인 의견입니다.", "screen": None,
            "status": "new", "created_at": created_at, "updated_at": created_at,
            "fixed_version": 0, "unread_fixed": False, "unread_ops_replies": 0,
            "replies": [], "news": None, "sender_label": "••••9f3d",
            "is_ai_tester": False, "sender_display": "QA 테스터",
            "sender_user_id": "u1"}


FEEDBACK = [_item("fb_z", "2026-12-11T00:21:00Z"),
            _item("fb_space", "2026-12-11 00:21:00"),
            _item("fb_boundary", "2026-12-11T15:30:00Z")]
AUDIT = [{"created_at": "2026-12-11T00:21:00Z", "actor_label": "관리자",
          "action": "feedback_status", "target_type": "feedback",
          "target_id": "fb_z"},
         {"created_at": "2026-12-11 15:30:00", "actor_label": "관리자",
          "action": "feedback_reply", "target_type": "feedback",
          "target_id": "fb_boundary"}]
ALERTS = {"ok": True, "configured": ["telegram"], "pending": 0,
          "pending_by_site": {},
          "channels": [{"channel": "telegram",
                        "last_success": "2026-12-11T00:21:00.000Z",
                        "last_failure": "2026-12-11 15:30:00",
                        "attempts": 3, "abandoned": 0}]}


class _Server:
    def __init__(self):
        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(STATIC), **kwargs)

            def log_message(self, *args):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.web.server_address[1]}/admin.html"

    def shutdown(self):
        self.web.shutdown()

    def stub(self, page):
        def handle(route):
            path = route.request.url.split("?")[0]

            def send(body, status=200):
                route.fulfill(status=status, content_type="application/json",
                              body=json.dumps(body))

            if path.endswith("/api/admin/session"):
                send(ADMIN_SESSION)
            elif path.endswith("/api/admin/feedback"):
                send({"ok": True, "feedback": FEEDBACK, "next_cursor": None})
            elif path.endswith("/api/admin/site-feedback"):
                send({"ok": True, "feedback": [], "next_cursor": None, "sites": []})
            elif path.endswith("/api/admin/ops-audit"):
                send({"ok": True, "audit": AUDIT})
            elif path.endswith("/api/admin/ops-alerts"):
                send(ALERTS)
            else:
                send({"ok": True, "feedback": [], "sites": [], "items": [],
                      "members": [], "news": [], "history": [], "journals": [],
                      "scores": []})

        page.route("**/api/admin/**", handle)
        page.route("**/admin-config.js", lambda route: route.fulfill(
            status=200, content_type="application/javascript",
            body='window.PADIEM_ADMIN_CONFIG='
                 '{b66AdminOrigin:"https://b66.example.test"};'))


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_admin_times_render_in_korea_time_even_when_browser_is_utc():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1000},
                                          timezone_id="UTC")
            page = context.new_page()
            server.stub(page)
            page.goto(server.base + "#ops", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
            dates = page.evaluate("""() => [...document.querySelectorAll('.ops-row-date')]
              .map((el) => el.textContent.trim())""")
            assert "2026. 12. 11. 09:21" in dates, dates
            assert "2026. 12. 12. 00:30" in dates, dates
            page.goto(server.base + "#audit", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsAuditBody td", timeout=15000)
            page.wait_for_timeout(400)
            audit_first_cells = page.evaluate("""() => [...document.querySelectorAll(
                '#opsAuditBody tr')].map((tr) => tr.firstElementChild?.textContent.trim())""")
            assert "2026. 12. 11. 09:21" in audit_first_cells, audit_first_cells
            assert "2026. 12. 12. 00:30" in audit_first_cells, audit_first_cells
            page.goto(server.base + "#alerts", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsAlertBody td", timeout=15000)
            page.wait_for_timeout(400)
            alert_cells = page.evaluate("""() => [...document.querySelectorAll(
                '#opsAlertBody td')].map((td) => td.textContent.trim())""")
            assert "2026. 12. 11. 09:21" in alert_cells, alert_cells
            assert "2026. 12. 12. 00:30" in alert_cells, alert_cells
            browser.close()
    finally:
        server.shutdown()
