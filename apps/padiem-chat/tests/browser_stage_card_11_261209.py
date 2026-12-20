"""AI 작업 상태 카드 PR1.1 (실제 브라우저, #9669 후속 2026-12-09).

- (가) 진행 줄이 완료·실패 줄 하나로 교체된다(행 수 불변, 소요 시간 표시).
- (나) PC 준비 줄이 pc_progress에서 실행 줄로 바뀌고, 확인 시점에
  디스패치가 없던 실패는 결과 미확인으로 본문 문구와 어긋나지 않는다.
- (다) 실패 턴은 본문 문장 하나만 남고, 빨간 상자는 본문이 있을 때 다시
  시도 단추만 보인다. 카드 빨간 요약 줄과 참고 코드는 화면에 없다.
캡처는 tempfile/cto-survey/pc-stage-captures 아래 s11-* 로 남긴다.
"""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import tempfile
import threading
import time
import unittest

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "static"
CAPTURES = Path(tempfile.gettempdir()) / "cto-survey" / "pc-stage-captures"

SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "홍대표", "email": "rep@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}
CONVERSATION_ID = "conv_pc_stage11"
USER_TEXT = "연결된 PC로 드라이브 확인"
SLOW_COPY = (
    "답변 준비가 늦어져 이번 요청은 완료하지 못했습니다. "
    "PC 작업 결과를 확인하지 못했습니다. 잠시 후 다시 시도해 주세요."
)
ERROR_CODE = "pc_dispatch_no_result_in_window"
FORBIDDEN = ("files_list", "claw.pc", "web_search", "tool_started", "tool_completed")


def _sse(*frames: tuple[str, dict]) -> bytes:
    return "".join(
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for event, data in frames
    ).encode("utf-8")


def _progress(kind: str, sequence: int, label: str, elapsed_ms=None) -> tuple[str, dict]:
    data = {"type": "progress", "kind": kind, "sequence": sequence, "label": label}
    if elapsed_ms is not None:
        data["elapsed_ms"] = elapsed_ms
    return ("progress", data)


def _done_ok() -> tuple[str, dict]:
    return ("done", {"done": True, "turn_status": "complete",
                     "conversation_id": CONVERSATION_ID})


def _frames_for(case: str) -> bytes:
    meta = ("meta", {"stream": True})
    if case == "pc-complete":
        return _sse(
            meta,
            _progress("tool_started", 1, "PC 작업을 준비하는 중이에요"),
            _progress("tool_completed", 2, "PC 작업을 마쳤어요", 3000),
            _progress("answer_started", 3, "답변을 만드는 중이에요"),
            ("delta", {"delta": "D 드라이브 사용 가능"}), _done_ok(),
        )
    if case == "retry":
        return _sse(
            meta,
            _progress("retry_started", 1, "다시 시도하는 중이에요"),
            _progress("retry_completed", 2, "다시 시도했어요", 2000),
            _progress("answer_started", 3, "답변을 만드는 중이에요"),
            ("delta", {"delta": "다시 시도한 답변"}), _done_ok(),
        )
    if case == "prefail":
        return _sse(
            meta,
            _progress("tool_started", 1, "PC 작업을 준비하는 중이에요"),
            _progress("tool_failed", 2, "PC 작업 결과를 확인하지 못했어요", 3000),
            ("delta", {"delta": SLOW_COPY}),
            ("done", {"done": True, "turn_status": "failed",
                      "error_code": ERROR_CODE,
                      "conversation_id": CONVERSATION_ID}),
        )
    if case == "error-frame":
        return _sse(
            meta,
            _progress("tool_started", 1, "웹 검색을 하는 중이에요"),
            ("error", {"error": {"code": "upstream_timeout", "message": ""}}),
        )
    raise AssertionError(case)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args) -> None:
        pass

    def do_POST(self):
        # pc-flip 전용: 준비 줄을 세우고 pc_progress에서 실행 줄로 뒤집힌 뒤
        # 완료까지 붙잡아 진행 중 화면을 찍는다.
        if not self.path.split("?")[0].endswith("/api/chat/stream"):
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            self.wfile.write(_sse(("meta", {"stream": True}),
                                  _progress("tool_started", 1, "PC 작업을 준비하는 중이에요")))
            self.wfile.flush()
            time.sleep(3.0)
            self.wfile.write(_sse(("progress", {
                "type": "progress", "kind": "pc_progress", "stage": "accepted",
                "sequence": 2, "label": "PC 요청을 받았어요"})))
            self.wfile.flush()
            time.sleep(12.0)
            self.wfile.write(_sse(
                _progress("tool_completed", 3, "PC 작업을 마쳤어요", 15000),
                _progress("answer_started", 4, "답변을 만드는 중이에요"),
                ("delta", {"delta": "D 드라이브 사용 가능"}), _done_ok()))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


class StageCard11(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = {"case": "pc-complete"}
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
        if path.endswith("/api/chat/stream") and self.state["case"] == "pc-flip":
            route.continue_()
        elif path.endswith("/api/auth/status"):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(SIGNED_IN))
        elif path.endswith("/api/chat/stream"):
            route.fulfill(status=200, content_type="text/event-stream",
                          body=_frames_for(self.state["case"]))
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

    def _submit(self, case: str, width: int):
        self.state["case"] = case
        context = self.browser.new_context(viewport={"width": width, "height": 950})
        page = context.new_page()
        page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
        context.route("**/*", self._route_handler)
        page.goto(f"http://127.0.0.1:{self.port}/")
        page.wait_for_selector("#messageInput")
        page.wait_for_timeout(1200)
        page.locator("#messageInput").fill(USER_TEXT)
        page.locator("#sendButton").click()
        return page

    def _card(self, page) -> dict:
        return page.evaluate("""() => {
          const articles = [...document.querySelectorAll('.assistant-message')];
          const article = articles[articles.length - 1];
          if (!article) return null;
          const rows = [...article.querySelectorAll('.capability-stage')]
            .map((row) => row.textContent.trim().replace(/^[•·]\\s*/, ''));
          const disclosure = article.querySelector('.capability-kit-disclosure');
          const heading = article.querySelector('.capability-kit-header > strong');
          const chip = article.querySelector('[data-turn-status-chip]');
          const box = article.querySelector('.error-box');
          const runtime = article.querySelector('[data-runtime-label]');
          const terminal = article.querySelector('[data-capability-terminal]');
          return {
            lifecycle: article.dataset.lifecycle || null,
            rows,
            heading: heading ? heading.textContent : null,
            open: disclosure ? disclosure.open : null,
            chipState: chip ? chip.dataset.turnStatus : null,
            boxText: box ? (box.innerText || '').trim() : null,
            retry: Boolean(article.querySelector('.error-box .retry-button')),
            runtimeText: runtime ? (runtime.textContent || '').trim() : null,
            terminalHidden: terminal ? terminal.hidden : null,
            terminalText: terminal ? (terminal.textContent || '').trim() : null,
            text: article.innerText || '',
          };
        }""")

    def _capture(self, page, name: str) -> Path:
        CAPTURES.mkdir(parents=True, exist_ok=True)
        path = CAPTURES / f"s11-{name}.png"
        page.screenshot(path=str(path), full_page=True)
        print(f"pc-stage11 capture[{name}]: {path}")
        return path

    def _assert_clean_copy(self, card: dict):
        for forbidden in FORBIDDEN:
            assert forbidden not in card["text"], (forbidden, card)

    def _wait_completed(self, page):
        page.wait_for_function(
            "() => { const a = [...document.querySelectorAll('.assistant-message')].pop();"
            " return a && a.dataset.lifecycle === 'completed'; }",
            timeout=20000,
        )

    def _wait_row(self, page, label: str):
        page.wait_for_function(
            "() => { const a = [...document.querySelectorAll('.assistant-message')].pop();"
            f" return a && (a.innerText || '').includes('{label}'); }}",
            timeout=20000,
        )

    def test_pc_progress_flips_preparing_row(self):
        # (나) 준비 줄이 pc_progress에서 실행 줄로 같은 행에서 바뀐다.
        for width in (1440, 360):
            with self.subTest(width=width):
                page = self._submit("pc-flip", width)
                try:
                    self._wait_row(page, "PC 작업을 준비하는 중이에요")
                    self._wait_row(page, "요청을 접수했어요.")
                    card = self._card(page)
                    assert card["rows"] == [
                        "요청을 전달했어요.", "요청을 접수했어요.",
                        "PC 작업을 준비하는 중이에요"], card
                    assert card["open"] is True, card
                    self._wait_row(page, "PC 작업을 하는 중이에요")
                    page.wait_for_timeout(1600)
                    card = self._card(page)
                    assert card["rows"] == [
                        "요청을 전달했어요.", "요청을 접수했어요.",
                        "PC 작업을 하는 중이에요"], card
                    assert card["lifecycle"] == "streaming", card
                    self._assert_clean_copy(card)
                    self._capture(page, f"pc-working-{width}")
                finally:
                    page.context.close()

    def test_pc_completion_replaces_preparing_row(self):
        # (가) 완료 프레임이 준비 행을 소요 시간과 함께 한 줄로 교체한다.
        for width in (1440, 360):
            with self.subTest(width=width):
                page = self._submit("pc-complete", width)
                try:
                    self._wait_completed(page)
                    card = self._card(page)
                    assert card["rows"] == [
                        "요청을 전달했어요.", "요청을 접수했어요.",
                        "PC 작업을 마쳤어요3초", "답변을 만드는 중이에요"], card
                    assert not any("준비하는 중이에요" in row for row in card["rows"]), card
                    assert not any("PC 작업을 하는 중이에요" == row for row in card["rows"]), card
                    assert card["heading"].startswith("작업 완료 · "), card
                    assert card["open"] is False, card
                    self._assert_clean_copy(card)
                    page.locator(".capability-kit-disclosure > summary").click()
                    assert self._card(page)["open"] is True
                    self._capture(page, f"pc-completed-{width}")
                finally:
                    page.context.close()

    def test_retry_pair_becomes_one_row(self):
        # (가) 이어가기·재시도 쌍도 같은 교체 규칙을 탄다.
        page = self._submit("retry", 1440)
        try:
            self._wait_completed(page)
            card = self._card(page)
            assert card["rows"] == [
                "요청을 전달했어요.", "요청을 접수했어요.",
                "다시 시도했어요2초", "답변을 만드는 중이에요"], card
            assert not any("다시 시도하는 중이에요" in row for row in card["rows"]), card
            self._assert_clean_copy(card)
        finally:
            page.context.close()

    def test_pre_dispatch_failure_one_sentence_button_only_box(self):
        # (나)(다) 등록 전 실패: 본문 문장 하나, 빨간 상자는 단추만,
        # 카드 요약 줄과 참고 코드는 없고, 헤더 라벨은 비어 있다.
        for width in (1440, 360):
            with self.subTest(width=width):
                page = self._submit("prefail", width)
                try:
                    page.wait_for_selector(".error-box .retry-button", timeout=15000)
                    card = self._card(page)
                    assert card["lifecycle"] == "failed", card
                    assert card["rows"] == [
                        "요청을 전달했어요.", "요청을 접수했어요.",
                        "PC 작업 결과를 확인하지 못했어요3초"], card
                    assert card["heading"] == "AI 작업 상태", card
                    assert card["chipState"] == "failed", card
                    assert SLOW_COPY in card["text"], card
                    assert "PC가 응답하지 않습니다" not in card["text"], card
                    assert "작업을 완료하지 못했습니다." not in card["text"], card
                    assert card["terminalHidden"] is not False, card
                    assert card["boxText"] == "다시 시도", card
                    assert "답변을 불러오지 못했습니다" not in card["text"], card
                    assert ERROR_CODE not in card["text"], card
                    assert "참고 코드" not in card["text"], card
                    assert card["runtimeText"] == "", card
                    self._assert_clean_copy(card)
                    self._capture(page, f"pc-prefail-{width}")
                finally:
                    page.context.close()

    def test_error_frame_without_body_keeps_box_copy_without_code(self):
        # (다) 본문이 없으면 기존 상자 문구를 유지하되 코드는 보이지 않고,
        # 서버 오류 프레임에는 연결 오류 헤더 라벨을 붙이지 않는다.
        page = self._submit("error-frame", 1440)
        try:
            page.wait_for_selector(".error-box .retry-button", timeout=15000)
            card = self._card(page)
            assert card["lifecycle"] == "timed_out", card
            assert card["rows"][-1] == "웹 검색을 하는 중이에요", card
            # interaction-polish normalizes the timed-out box copy (#9632 후속).
            assert "답이 늦었습니다." in card["boxText"], card
            assert "정해진 시간 안에 답이 완료되지 않았습니다. 다시 시도할 수 있습니다." in card["boxText"], card
            assert "upstream_timeout" not in card["text"], card
            assert "참고 코드" not in card["text"], card
            assert card["runtimeText"] == "", card
            assert "작업을 완료하지 못했습니다." not in card["text"], card
            self._assert_clean_copy(card)
        finally:
            page.context.close()


if __name__ == "__main__":
    unittest.main()
