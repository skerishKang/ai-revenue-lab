"""#9632 후속: 실패→새로고침→다시 시도 흐름 (실제 브라우저).

1. 첫 전송은 답변 한 조각 뒤 멈춤 오류로 끝난다. 화면에는 멈춤 문구와
   다시 시도 버튼이 보인다.
2. 새로고침해 저장된 대화를 다시 열면 실패 턴과 다시 시도 버튼이 그대로
   보인다.
3. 다시 시도를 누르면 같은 질문을 한 번만 다시 보내고 답변이 도착한다.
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
CONVERSATION_ID = "conv_9632_failed"
STALL_COPY = "모델 응답이 멈췄습니다. 다시 시도해 주세요."
USER_TEXT = "실패 흐름 시험 질문"
ANSWER_TEXT = "정상 답변입니다"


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


class FailedTurnRetry(unittest.TestCase):
    def test_failure_survives_reload_and_retry_succeeds_once(self):
        state = {"stream_calls": 0, "retried": False}
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def detail_body():
            if state["retried"]:
                messages = [
                    {"role": "user", "content": USER_TEXT},
                    {"role": "assistant", "content": ANSWER_TEXT},
                ]
            else:
                messages = [
                    {"role": "user", "content": USER_TEXT},
                    {"role": "assistant", "content": STALL_COPY,
                     "failed": True, "error_code": "model_stalled"},
                ]
            return {"ok": True, "conversation": {
                "id": CONVERSATION_ID, "title": USER_TEXT, "project_id": None,
                "messages": messages}}

        def route_handler(route):
            url = route.request.url
            path = url.split("?")[0]
            if path.endswith("/api/auth/status"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(SIGNED_IN))
            elif path.endswith("/api/chat/stream"):
                state["stream_calls"] += 1
                if state["stream_calls"] == 1:
                    body = _sse(
                        ("meta", {"stream": True}),
                        ("delta", {"delta": "부분 답변"}),
                        ("error", {"error": {"code": "upstream_timeout", "message": STALL_COPY},
                                   "conversation_id": CONVERSATION_ID}),
                    )
                else:
                    state["retried"] = True
                    body = _sse(
                        ("meta", {"stream": True}),
                        ("delta", {"delta": ANSWER_TEXT}),
                        ("done", {"done": True, "conversation_id": CONVERSATION_ID}),
                    )
                route.fulfill(status=200, content_type="text/event-stream", body=body)
            elif path.endswith("/api/conversations/" + CONVERSATION_ID):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(detail_body(), ensure_ascii=False))
            elif path.endswith("/api/conversations"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "conversations": [
                                  {"id": CONVERSATION_ID, "title": USER_TEXT,
                                   "updated_at": "2026-12-09"}], "has_more": False},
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

                # 1) 전송 → 멈춤 오류 카드와 다시 시도 버튼
                page.locator("#messageInput").fill(USER_TEXT)
                page.locator("#sendButton").click()
                page.wait_for_selector(".error-box .retry-button", timeout=15000)
                live_text = page.locator("#messageList").inner_text()
                assert live_text.count("모델 응답이 멈췄습니다.") == 1, \
                    "live failure shows the stall heading once"
                assert "다시 시도하면 이어서 받습니다." in live_text, \
                    "live failure shows the short retry guide"
                assert state["stream_calls"] == 1

                # 2) 새로고침 → 저장된 대화를 열면 실패 턴과 버튼이 그대로 보인다
                page.reload()
                page.wait_for_selector("#messageInput")
                page.wait_for_selector("#historyList .recent-item.history-item", timeout=15000)
                page.evaluate("""() => {
                  document.getElementById("historyList")
                    .querySelector(".recent-item.history-item")?.click();
                }""")
                page.wait_for_selector(".assistant-message .retry-button", timeout=15000)
                assert STALL_COPY in page.locator("#messageList").inner_text(), \
                    "failed turn survives reload"
                assert USER_TEXT in page.locator("#messageList").inner_text()

                # 3) 다시 시도 → 같은 질문을 한 번만 다시 보내 답변이 도착한다
                page.locator(".assistant-message .retry-button").first.click()
                page.wait_for_function(
                    f"() => document.getElementById('messageList')?.innerText?.includes('{ANSWER_TEXT}')",
                    timeout=15000,
                )
                assert state["stream_calls"] == 2, "retry resends the turn exactly once"
                browser.close()
        finally:
            httpd.shutdown()


if __name__ == "__main__":
    unittest.main()
