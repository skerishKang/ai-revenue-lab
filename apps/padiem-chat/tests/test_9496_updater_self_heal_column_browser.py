"""#9496: the admin "updater" column states why an unmanaged PC waits or failed, and that it is retried."""
import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
ORIGIN = "http://ops-pc-self-heal.invalid"
ROWS = [
    ({"action": "reinstall_required", "reason": "system_denied"}, "자동 갱신 제외 · SYSTEM 권한 없음"),
    ({"action": "pending", "reason": "self_heal_pending"}, "자가 복구 대기 · 다음 확인 대기"),
    ({"action": "pending", "reason": "offline"}, "자가 복구 대기 · PC 연결 끊김"),
    ({"action": "queued", "reason": "awaiting_receipt"}, "응답 대기 중 · 응답 대기"),
    ({"action": "updated", "reason": "registered"}, "갱신 완료 · 등록 완료"),
    ({"action": "failed", "reason": "registration_failed", "retry": "scheduled"},
     "실패 · 등록 실패 · 다음 주기에 다시 시도"),
    ({"action": "failed", "reason": "registration_failed", "retry": "exhausted"},
     "실패 · 등록 실패 · 재시도 한도 도달"),
    ({"action": "failed", "reason": "no_such_word", "retry": "scheduled"},
     "실패 · 원인 확인 불가 · 다음 주기에 다시 시도"),
    ({"action": "reinstall_required", "reason": "status_missing"}, "재설치 필요 · 상태 파일 없음"),
]


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_the_updater_column_shows_the_self_heal_state_and_retry():
    devices = [{"device_id": "node//pc-%02d" % number, "helper_version": "0.3.0-rc2",
                "received_at": "2026-12-06T01:02:03Z", "updater_registration": row}
               for number, (row, _) in enumerate(ROWS)]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()

            def route(intercept):
                path = urlsplit(intercept.request.url).path
                if path == "/api/admin/session":
                    data = {"ok": True, "authenticated": True, "role": "ADMIN",
                            "capabilities": {"admin_hub": True, "chat_admin": True}}
                elif path == "/api/admin/ops-pc-versions":
                    data = {"ok": True, "rollout": None, "devices": devices}
                elif path.startswith("/api/"):
                    data = {"ok": True, "members": [], "feedback": [], "audit": []}
                else:
                    file = STATIC / path.lstrip("/")
                    intercept.fulfill(path=str(file)) if file.is_file() else intercept.fulfill(status=404, body="")
                    return
                intercept.fulfill(content_type="application/json", body=json.dumps(data))

            page.route(ORIGIN + "/**", route)
            page.goto(ORIGIN + "/admin.html#pc", wait_until="domcontentloaded")
            page.wait_for_selector("#opsPcVersionsBody tr")
            rows = page.locator("#opsPcVersionsBody tr")
            assert rows.count() == len(ROWS)
            shown = [rows.nth(number).locator("td").all_inner_texts()[-1] for number in range(len(ROWS))]
            assert shown == [text for _, text in ROWS]
            page.close()
        finally:
            browser.close()
