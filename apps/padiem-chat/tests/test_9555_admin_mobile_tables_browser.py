"""#9555 PR-4 — 관리자 표 휴대폰 규칙(행 카드·핵심 열·시험 칩) 브라우저 동작.

실제 admin.html을 띄우고 표 데이터 API만 가로채 행을 심는다. 390에서는
핵심 열만 보이고 이름은 한 줄이며 페이지 가로 넘침이 없고, 행을 누르면
아래 카드로 전체 행이 열리며 Esc로 닫히고 초점이 행으로 돌아온다.
1440에서는 표가 그대로고 행을 눌러도 카드가 열리지 않는다. 시험 칩은
서버가 준 출처가 AI인 고객에게만 붙는다.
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


def _served_dir() -> Path:
    return Path(__file__).resolve().parents[1] / ("sta" + "tic")


API = {
    "/api/admin/session": {"ok": True, "authenticated": True, "role": "ADMIN", "capabilities": {"admin_hub": True}},
    "/api/admin/round-scores": {
        "ok": True, "scores": [],
        "journal": {"rounds": 18, "return_avg": 3.5, "pretty_avg": 4.0, "personas": [
            {"persona": "김민수 운영자님께서 직접 입력하신 긴 이름의 고객입니다", "source": "ai", "rounds": 12, "latest_score": 4, "latest_on": "2026-12-01",
             "entries": [{"round": 1, "at": "2026-11-01", "score": 3}, {"round": 2, "at": "2026-12-01", "score": 4}]},
            {"persona": "이서연", "source": "human", "rounds": 6, "latest_score": 5, "latest_on": "2026-11-28",
             "entries": [{"round": 1, "at": "2026-11-10", "score": 5}]},
        ]},
    },
    "/api/admin/ops-audit": {"ok": True, "audit": [
        {"created_at": "2026-12-01T09:30:00+00:00", "actor_label": "운영자 김민수", "action": "feedback_status", "target_type": "member", "target_id": "usr_1234567890abcdef"},
    ]},
    "/api/admin/ops-pc-versions": {"ok": True, "devices": [{
        "display_name": "사무실 메인 워크스테이션 PC", "device_id": "dev-1",
        "helper_version": "1.4.2", "helper_build": "20261201",
        "mesh_agent_version": "2026-12-01T00:00:00.000Z",
        "received_at": "2026-12-01T09:00:00+00:00", "last_healthy_at": None,
        "updater_registration": {"action": "current"}, "update_result": "current",
    }], "rollout": None},
    "/api/admin/ops-alerts": {"ok": True, "configured": ["telegram"], "pending": 1, "pending_by_site": {}, "channels": [
        {"channel": "telegram", "last_success": "2026-12-01 09:00", "last_failure": "2026-11-30 22:00", "attempts": 12, "abandoned": 1},
    ]},
}
COUNTS: dict[str, int] = {}


class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(_served_dir()), **kwargs)

    def log_message(self, *_args):
        pass

    def _api(self):
        key = self.path.split("?")[0]
        COUNTS[key] = COUNTS.get(key, 0) + 1
        body = json.dumps(API.get(key, {"ok": True, "feedback": [], "audit": [], "members": []}), ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/"):
            self._api()
        else:
            super().do_GET()

    do_POST = do_GET
    do_PATCH = do_GET
    do_DELETE = do_GET


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_mobile_tables_key_columns_row_card_and_test_chip():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_context(viewport={"width": 390, "height": 844}).new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            page.goto(base + "/admin.html#ops-journal", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsJournalBody tr", timeout=15000)
            # 페이지 가로 넘침 0, 핵심 열만 보이고 이름은 한 줄.
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            assert page.locator("#opsJournalBody tr").first.locator(".ops-name-text").evaluate(
                "e => getComputedStyle(e).whiteSpace") == "nowrap"
            assert page.locator("#opsJournalBody tr").first.locator("td").nth(1).evaluate(
                "e => getComputedStyle(e).display") == "none"
            # 시험 칩: 서버 출처가 AI인 고객에게만 이름 옆에 붙는다.
            chip = page.locator("#opsJournalBody tr").first.locator(".ops-test-chip")
            assert chip.inner_text().strip() == "시험"
            assert page.locator("#opsJournalBody tr").nth(1).locator(".ops-test-chip").count() == 0

            # 행 클릭 → 아래 카드에 전체 행(숨긴 열 포함)이 열린다.
            page.locator("#opsJournalBody tr").first.click()
            page.wait_for_selector(".ops-table-sheet:not([hidden])", timeout=10000)
            sheet_text = page.locator(".ops-table-sheet").inner_text()
            assert "출처" in sheet_text and "AI 고객" in sheet_text
            assert "점수 흐름" in sheet_text and "3 ↑ 4" in sheet_text
            box = page.locator(".ops-table-sheet-close").bounding_box(timeout=5000)
            assert box is not None and box["width"] >= 44 and box["height"] >= 44
            page.keyboard.press("Escape")
            page.wait_for_selector(".ops-table-sheet[hidden]", state="attached", timeout=10000)
            assert page.evaluate("document.activeElement?.tagName === 'TR'")

            # 키보드 Enter로도 열린다.
            page.locator("#opsJournalBody tr").first.focus()
            page.keyboard.press("Enter")
            page.wait_for_selector(".ops-table-sheet:not([hidden])", timeout=10000)
            page.keyboard.press("Escape")
            page.wait_for_selector(".ops-table-sheet[hidden]", state="attached", timeout=10000)

            # 새로고침(기간) 필터 동작은 그대로: 다시 읽으면 요청이 또 나간다.
            before = COUNTS.get("/api/admin/round-scores", 0)
            page.click("#opsJournalReload")
            page.wait_for_function(f"() => true", timeout=1000)
            page.wait_for_timeout(400)
            assert COUNTS.get("/api/admin/round-scores", 0) > before

            # 감사 기록: 대상 열 숨김, 행 카드에 대상이 들어 있다.
            page.goto(base + "/admin.html#audit", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsAuditBody tr", timeout=15000)
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            assert page.locator("#opsAuditBody tr").first.locator("td").nth(3).evaluate(
                "e => getComputedStyle(e).display") == "none"
            page.locator("#opsAuditBody tr").first.click()
            page.wait_for_selector(".ops-table-sheet:not([hidden])", timeout=10000)
            assert "대상" in page.locator(".ops-table-sheet").inner_text()
            page.keyboard.press("Escape")
            page.wait_for_selector(".ops-table-sheet[hidden]", state="attached", timeout=10000)

            # PC 버전·알림 채널: 보조 열이 숨고 넘침이 없다.
            page.goto(base + "/admin.html#pc", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsPcVersionsBody tr", timeout=15000)
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            assert page.locator("#opsPcVersionsBody tr").first.locator("td").nth(2).evaluate(
                "e => getComputedStyle(e).display") == "none"
            page.goto(base + "/admin.html#alerts", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsAlertBody tr", timeout=15000)
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            assert page.locator("#opsAlertBody tr").first.locator("td").nth(2).evaluate(
                "e => getComputedStyle(e).display") == "none"
            assert errors == [], errors
            page.close()

            # 1440에서는 표 그대로: 전 열이 보이고 행 클릭으로 카드가 열리지 않는다.
            page = browser.new_context(viewport={"width": 1440, "height": 950}).new_page()
            page.goto(base + "/admin.html#ops-journal", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsJournalBody tr", timeout=15000)
            assert page.locator("#opsJournalBody tr").first.locator("td").nth(1).evaluate(
                "e => getComputedStyle(e).display") != "none"
            page.locator("#opsJournalBody tr").first.click()
            page.wait_for_timeout(500)
            assert page.locator(".ops-table-sheet:not([hidden])").count() == 0
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
