"""PC 실패·완료 상태 카드 (실제 브라우저, CTO 승인 2026-12-09).

서버가 보내는 프레임(도구 진행 + 답변 + done)을 그대로 재현해 카드의 최종
상태를 고정한다.
- dispatch 없음 윈도우 만료: 실패 상태, 새 안내 문구, 다시 시도 단추.
  PC 확인 문구와 완료 문구는 나타나지 않는다.
- dispatch 등록 후 PC 무응답 확정: 같은 실패 카드에 PC 안내 문구.
- dispatch 등록 후 결과 대기: 진행 중 카드, 계속 진행 문구, 칩 "진행 중".
- 성공: 완료 카드, 칩 "완료", 다시 시도 단추 없음.
캡처는 tempfile/cto-survey/pc-state-captures 아래에 경우별로 남긴다.
"""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import tempfile
import threading
import unittest

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "static"
CAPTURES = Path(tempfile.gettempdir()) / "cto-survey" / "pc-state-captures"

SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "홍대표", "email": "rep@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}
CONVERSATION_ID = "conv_pc_state"
RUN_ID = "chat_pcq_" + "a" * 32
USER_TEXT = "연결된 PC로 드라이브 확인"
SLOW_COPY = (
    "답변 준비가 늦어져 이번 요청은 완료하지 못했습니다. "
    "PC 작업 결과를 확인하지 못했습니다. 잠시 후 다시 시도해 주세요."
)
PC_COPY = (
    "PC가 응답하지 않습니다. PC가 켜져 있고 PADIEM 연결 프로그램이 "
    "실행 중인지 확인한 뒤 다시 시도해 주세요."
)
WAITING_COPY = "PC 작업은 계속 진행 중입니다. 결과가 오면 이 대화에서 다시 볼 수 있습니다."
OK_COPY = "D 드라이브 사용 가능"
ERROR_CODE = "pc_dispatch_no_result_in_window"


def _sse(*frames: tuple[str, dict]) -> bytes:
    return "".join(
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for event, data in frames
    ).encode("utf-8")


def _frames_for(case: str) -> bytes:
    if case == "slow":
        return _sse(
            ("tool", {"id": "pc_tool", "status": "failed"}),
            ("delta", {"delta": SLOW_COPY}),
            ("done", {"done": True, "turn_status": "failed",
                      "error_code": ERROR_CODE,
                      "conversation_id": CONVERSATION_ID}),
        )
    if case == "pcfailed":
        return _sse(
            ("tool", {"id": "pc_tool", "status": "failed"}),
            ("delta", {"delta": PC_COPY}),
            ("done", {"done": True, "turn_status": "failed",
                      "error_code": ERROR_CODE,
                      "conversation_id": CONVERSATION_ID}),
        )
    if case == "pending":
        return _sse(
            ("tool", {"id": "pc_tool", "status": "started"}),
            ("delta", {"delta": WAITING_COPY}),
            ("done", {"done": True, "turn_status": "in_progress",
                      "pc_pending": True, "run_id": RUN_ID,
                      "conversation_id": CONVERSATION_ID}),
        )
    return _sse(
        ("tool", {"id": "pc_tool", "status": "completed"}),
        ("delta", {"delta": OK_COPY}),
        ("done", {"done": True, "turn_status": "complete",
                  "conversation_id": CONVERSATION_ID}),
    )


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args) -> None:
        pass


class PcStateCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = {"case": "success"}
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.httpd.shutdown()

    def _route_handler(self, route):
        url = route.request.url
        path = url.split("?")[0]
        if path.endswith("/api/auth/status"):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(SIGNED_IN))
        elif path.endswith("/api/chat/stream"):
            route.fulfill(status=200, content_type="text/event-stream",
                          body=_frames_for(self.state["case"]))
        elif "/pending-result" in path:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"result": {
                              "run_id": RUN_ID,
                              "conversation_id": CONVERSATION_ID,
                              "status": "running",
                          }}))
        elif path.endswith("/api/conversations"):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "conversations": [],
                                           "has_more": False}))
        elif "/api/projects" in url:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "projects": [], "has_more": False}))
        elif "/api/" in url:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True}))
        else:
            route.continue_()

    def _submit(self, case: str):
        self.state["case"] = case
        context = self.browser.new_context(viewport={"width": 1440, "height": 950})
        try:
            page = context.new_page()
            page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
            context.route("**/*", self._route_handler)
            page.goto(f"http://127.0.0.1:{self.port}/")
            page.wait_for_selector("#messageInput")
            page.wait_for_timeout(1200)
            page.locator("#messageInput").fill(USER_TEXT)
            page.locator("#sendButton").click()
            return page
        except Exception:
            context.close()
            raise

    def _card_state(self, page) -> dict:
        return page.evaluate("""() => {
          const articles = [...document.querySelectorAll('.assistant-message')];
          const article = articles[articles.length - 1];
          if (!article) return null;
          const chip = article.querySelector('[data-turn-status-chip]');
          return {
            lifecycle: article.dataset.lifecycle || null,
            chipState: chip ? chip.dataset.turnStatus : null,
            chipText: chip ? chip.textContent : null,
            text: article.innerText || '',
            retry: Boolean(article.querySelector('.error-box .retry-button')),
          };
        }""")

    def _capture(self, page, case: str) -> Path:
        CAPTURES.mkdir(parents=True, exist_ok=True)
        path = CAPTURES / f"{case}.png"
        page.screenshot(path=str(path), full_page=True)
        return path

    def _finish(self, page, case: str):
        path = self._capture(page, case)
        print(f"pc-state capture[{case}]: {path}")
        page.context.close()

    def test_no_dispatch_expiry_card_is_failed_with_retry(self):
        page = self._submit("slow")
        try:
            page.wait_for_selector(".error-box .retry-button", timeout=15000)
            card = self._card_state(page)
            assert card["lifecycle"] == "failed", card
            assert card["chipState"] == "failed", card
            assert "실패" in card["chipText"], card
            assert SLOW_COPY in card["text"], card
            assert "PC가 응답하지 않습니다" not in card["text"], card
            assert "작업을 완료했습니다." not in card["text"], card
            assert "결과 보고 없음" not in card["text"], card
        finally:
            self._finish(page, "slow")

    def test_registered_dispatch_failure_card_shows_pc_copy(self):
        page = self._submit("pcfailed")
        try:
            page.wait_for_selector(".error-box .retry-button", timeout=15000)
            card = self._card_state(page)
            assert card["lifecycle"] == "failed", card
            assert card["chipState"] == "failed", card
            assert PC_COPY in card["text"], card
            assert "작업을 완료했습니다." not in card["text"], card
            assert "결과 보고 없음" not in card["text"], card
        finally:
            self._finish(page, "pcfailed")

    def test_pending_card_stays_in_progress(self):
        page = self._submit("pending")
        try:
            page.wait_for_function(
                "() => { const a = [...document.querySelectorAll('.assistant-message')].pop();"
                " return a && a.dataset.lifecycle === 'streaming'"
                " && a.querySelector('[data-turn-status-chip]'); }",
                timeout=15000,
            )
            page.wait_for_timeout(600)
            card = self._card_state(page)
            assert card["lifecycle"] == "streaming", card
            assert card["chipState"] == "in_progress", card
            assert "진행 중" in card["chipText"], card
            assert WAITING_COPY in card["text"], card
            assert card["retry"] is False, card
            assert "결과 보고 없음" not in card["text"], card
        finally:
            self._finish(page, "pending")

    def test_success_card_completes(self):
        page = self._submit("success")
        try:
            page.wait_for_function(
                "() => { const a = [...document.querySelectorAll('.assistant-message')].pop();"
                " return a && a.dataset.lifecycle === 'completed'"
                " && a.querySelector('[data-turn-status-chip]'); }",
                timeout=15000,
            )
            card = self._card_state(page)
            assert card["lifecycle"] == "completed", card
            assert card["chipState"] == "complete", card
            assert "완료" in card["chipText"], card
            assert OK_COPY in card["text"], card
            assert card["retry"] is False, card
        finally:
            self._finish(page, "success")


if __name__ == "__main__":
    unittest.main()
