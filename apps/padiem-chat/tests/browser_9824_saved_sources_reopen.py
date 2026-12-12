"""#9824 후속: 출처가 있는 답을 새로고침해 다시 열면 출처가 남는지 (실제 브라우저).

1. 첫 전송은 검색 출처를 담은 완료 프레임으로 끝난다. 화면에 출처
   목록(접힌 요약)이 보인다.
2. 새로고침해 저장된 대화를 다시 열면 그 턴에 같은 출처 목록이
   다시 보이고, 요약을 펼칠 수 있다.
"""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import threading
import unittest

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "static"

SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "홍대표", "email": "rep@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}
CONVERSATION_ID = "conv_9824_sources"
USER_TEXT = "서울과 부산 인구를 출처와 함께 표로 알려줘"
ANSWER_TEXT = "서울 인구 [1] 부산 인구 [2]\n\n| 도시 | 인구 |\n| --- | --- |\n| 서울 | 약 966만 명 |\n| 부산 | 약 330만 명 |"
EVIDENCE = [
    {"url": "https://index.example/stat", "title": "국가통계 지표",
     "retrieved_at": "2026-12-12T00:00:00Z"},
    {"url": "https://city.example/population", "title": "시도 인구 현황",
     "retrieved_at": "2026-12-12T01:00:00Z"},
]


def _sse(*frames: tuple[str, dict]) -> bytes:
    return "".join(
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for event, data in frames
    ).encode("utf-8")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args) -> None:
        pass


class SavedSourcesReopen(unittest.TestCase):
    def test_sources_survive_reopen_and_expand(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def detail_body():
            return {"ok": True, "conversation": {
                "id": CONVERSATION_ID, "title": USER_TEXT, "project_id": None,
                "messages": [
                    {"role": "user", "content": USER_TEXT},
                    {"role": "assistant", "content": ANSWER_TEXT,
                     "sources": EVIDENCE},
                ]}}

        def route_handler(route):
            url = route.request.url
            path = url.split("?")[0]
            if path.endswith("/api/auth/status"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(SIGNED_IN))
            elif path.endswith("/api/chat/stream"):
                body = _sse(
                    ("meta", {"stream": True}),
                    ("delta", {"delta": ANSWER_TEXT}),
                    ("done", {"done": True, "conversation_id": CONVERSATION_ID,
                              "evidence": EVIDENCE}),
                )
                route.fulfill(status=200, content_type="text/event-stream", body=body)
            elif path.endswith("/api/conversations/" + CONVERSATION_ID):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(detail_body(), ensure_ascii=False))
            elif path.endswith("/api/conversations"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "conversations": [
                                  {"id": CONVERSATION_ID, "title": USER_TEXT,
                                   "updated_at": "2026-12-12"}], "has_more": False},
                                  ensure_ascii=False))
            elif "/api/projects" in url:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "projects": [], "has_more": False}))
            elif "/api/" in url:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True}))
            else:
                route.continue_()

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()
                context = browser.new_context(viewport={"width": 1440, "height": 950})
                context.add_init_script(
                    "try { window.localStorage.setItem('padiem.chat.sidebar.historyExpanded', '1'); } catch (e) {}"
                )
                page = context.new_page()
                page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
                context.route("**/*", route_handler)
                page.goto(f"http://127.0.0.1:{port}/")
                page.wait_for_selector("#messageInput")
                page.wait_for_timeout(1200)

                # 1) 전송 → 완료 프레임의 출처가 접힌 목록으로 보인다
                page.locator("#messageInput").fill(USER_TEXT)
                page.locator("#sendButton").click()
                page.wait_for_selector(".answer-sources .answer-source-item", state="attached", timeout=15000)
                assert page.locator(".answer-sources .answer-source-item").count() == 2, \
                    "live answer shows both sources"

                # 2) 새로고침 → 저장된 대화를 열면 같은 출처 목록이 다시 보인다
                page.reload()
                page.wait_for_selector("#messageInput")
                page.wait_for_selector("#historyList .recent-item.history-item", timeout=15000)
                page.evaluate("""() => {
                  document.getElementById("historyList")
                    .querySelector(".recent-item.history-item")?.click();
                }""")
                page.wait_for_selector(".answer-sources .answer-source-item", state="attached", timeout=15000)
                assert page.locator(".answer-sources .answer-source-item").count() == 2, \
                    "reopened answer keeps both sources"

                # 3) 출처 요약을 펼칠 수 있다
                page.locator(".answer-sources-toggle").first.click()
                page.wait_for_function(
                    "() => document.querySelector('.answer-sources-toggle')"
                    "?.getAttribute('aria-expanded') === 'true'",
                    timeout=15000,
                )
                browser.close()
        finally:
            httpd.shutdown()


if __name__ == "__main__":
    unittest.main()
