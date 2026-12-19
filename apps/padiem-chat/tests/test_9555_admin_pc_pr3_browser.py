"""#9555 PR-3 — PC 페이지 세부 계약 (실제 브라우저, 정적 서버 + API 대역).

1. 본문 중복 소제목 "PC"는 없고 머리 제목만 남는다.
2. PC 관리(계약) 목록은 불릿 없는 한 줄 셀이고, 이름과 상태가 분리되며,
   관리 표시는 기본 체크박스가 아닌 공통 스위치 모양이다.
3. 설명 글자는 왼쪽 정렬이다.
4. PC 버전 현황의 세 구역(단계적 배포·업데이터 갱신·PC별 버전)에 소제목이 있다.
5. 공유 폴더 승인 단추는 44px 이상이고, 390폭에서 페이지 가로 넘침이 없다.
기능·서버 호출(경로와 몸통)은 종전과 같다.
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
LINKS = [
    {"link_id": "link1", "label": "PADIEM-COMMAND", "mesh_node_id": "node1",
     "state": "active",
     "share_candidates": [{"root_ref": "root1", "label": "공유 문서",
                           "mapped_drive": "G:", "path": "G:/share"}]},
    {"link_id": "link2", "label": "OFFICE-PC", "mesh_node_id": "node2",
     "state": "active", "share_candidates": []},
]
ROLLOUT = {"initialized": True, "revision": 7, "stage": "internal",
           "percent": 25, "stable": {"version": "0.3.0-rc1"},
           "target": {"version": "0.3.0-rc2", "sha256": "d" * 64},
           "groups": {name: {"total": 1, "updated": 0, "failed": 0, "rollback": 0}
                      for name in ("internal", "percentage", "remaining")}}
DEVICES = [{"display_name": "PADIEM-COMMAND", "helper_version": "0.3.0",
            "helper_build": "2026.12.01",
            "mesh_agent_version": "2026-12-01T00:00:00.000Z",
            "received_at": "2026-12-01T00:00:00.000Z",
            "update_result": "current",
            "updater_registration": {"action": "current"}}]


class _Server:
    def __init__(self):
        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(STATIC), **kwargs)

            def log_message(self, *args):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.managed = {"link1": True, "link2": False}
        self.posts = []

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.web.server_address[1]}/admin.html"

    def shutdown(self):
        self.web.shutdown()

    def stub(self, page):
        server = self

        def handle(route):
            path = route.request.url.split("?")[0]
            method = route.request.method

            def send(body, status=200):
                route.fulfill(status=status, content_type="application/json",
                              body=json.dumps(body))

            if path.endswith("/api/admin/session"):
                send(ADMIN_SESSION)
            elif path.endswith("/api/pc/pairings") and method == "GET":
                send({"ok": True, "links": LINKS})
            elif "/api/pc/devices/" in path and path.endswith("/managed"):
                link_id = path.rsplit("/", 2)[-2]
                if method == "POST":
                    data = json.loads(route.request.post_data or "{}")
                    server.posts.append(("managed", link_id, data))
                    server.managed[link_id] = bool(data.get("managed"))
                    send({"ok": True, "link": {"managed": server.managed[link_id]}})
                else:
                    send({"ok": True, "managed": server.managed.get(link_id, False)})
            elif "/api/pc/pairings/" in path and path.endswith("/roots") and method == "POST":
                data = json.loads(route.request.post_data or "{}")
                server.posts.append(("roots", path, data))
                send({"ok": True})
            elif path.endswith("/api/ops/pc/self-heal"):
                send({"ok": True, "reports": []})
            elif path.endswith("/api/admin/ops-pc-versions"):
                send({"ok": True, "rollout": ROLLOUT, "devices": DEVICES})
            elif "/api/" in path:
                send({"ok": True})
            else:
                route.continue_()

        page.route("**/api/**", handle)


def _open_pc(page, server, width=1440, height=950):
    server.stub(page)
    page.goto(server.base + "#pc", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector("#pagePc:not([hidden])", timeout=15000)
    page.wait_for_selector("#pcManagedList li", timeout=15000)
    page.wait_for_selector("#opsPcVersionsBody tr", timeout=15000)


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_pc_page_structure_cells_alignment_and_toggle():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 950})
            _open_pc(page, server)

            # 중복 소제목은 없고 머리 제목만 PC다.
            assert page.locator("#pcPageHeading").count() == 0
            assert page.locator("[data-frame-title]").first.inner_text() == "PC"

            # 한 줄 셀: 불릿 없음, 이름·상태 분리, 공통 스위치 모양.
            rows = page.locator("#pcManagedList li")
            assert rows.count() == 2
            list_style = page.locator("#pcManagedList").evaluate(
                "(e) => getComputedStyle(e).listStyleType")
            assert list_style == "none"
            first = rows.nth(0)
            assert first.locator("strong").inner_text() == "PADIEM-COMMAND"
            assert first.locator(".capability-value").inner_text() == "관리 PC"
            assert "·" in first.locator(".target-title").inner_text()
            box = first.locator('input[type="checkbox"]')
            assert box.evaluate("(e) => getComputedStyle(e).opacity") == "0"
            assert first.locator(".switch-track").count() == 1
            second = rows.nth(1)
            assert second.locator(".capability-value").inner_text() == "일반 PC"

            # 설명은 왼쪽 정렬이다(PC 페이지 캡션 전부).
            aligns = page.evaluate("""() => [...document.querySelectorAll(
                '#pagePc .caption-note')].map((e) => getComputedStyle(e).textAlign)""")
            assert aligns and set(aligns) == {"left"}, aligns

            # 버전 현황 세 구역에 소제목이 순서대로 있다.
            headings = page.locator("#pcPanel h4").all_inner_texts()
            assert headings == ["도우미 단계적 배포", "업데이터 갱신", "PC별 버전"], headings

            # 공유 폴더 승인 단추는 44px 이상이다.
            approve = page.locator("#pcManagedList .ops-reload").first
            box2 = approve.bounding_box()
            assert box2 and box2["height"] >= 44, box2

            # 스위치를 켜면 종전 몸통으로 표시하고 상태 글자도 바뀐다.
            second.locator("label.target").click()
            page.wait_for_function(
                "() => document.querySelectorAll('#pcManagedList li')[1]"
                ".querySelector('.capability-value').textContent === '관리 PC'",
                timeout=10000)
            assert ("managed", "link2", {"managed": True}) in server.posts

            # 승인 단추는 종전 경로·동의 문구 그대로 보낸다.
            page.locator("#pcManagedList .ops-reload").first.click()
            page.wait_for_selector("#pcManagedList li", timeout=15000)
            roots = [post for post in server.posts if post[0] == "roots"]
            assert roots and roots[0][2] == {
                "root_ref": "root1", "consent": "이 공유 폴더 안만 열린다"}, roots
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_pc_page_does_not_overflow_at_390():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 390, "height": 844})
            _open_pc(page, server)
            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 0, overflow
            browser.close()
    finally:
        server.shutdown()
