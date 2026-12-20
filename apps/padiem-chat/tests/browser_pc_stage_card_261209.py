"""AI 작업 상태 카드 단계 표시 (실제 브라우저, CTO 승인 PR1 2026-12-09).

서버 단일 순번이 발급한 단계 프레임(progress/meta/delta/done)을 재현해
카드의 줄 순서와 최종 접힘 상태를 고정한다.
- (가) 직접 답변 턴 (나) 웹 검색 턴 (다) PC 작업 턴: 순서 고정 + 완료 접힘
- (라) 첫 글자 15초 지연 안내: 표시되고 답이 오면 지워진다
- (마) 실패 턴: 실패 행 순서, 실패 카드와 다시 시도, 완료 제목 없음
내부 도구 이름·모델 이름이 카드 텍스트에 없음을 모든 경우에 검사한다.
캡처는 tempfile/cto-survey/pc-stage-captures 아래에 경우·폭별로 남긴다.
"""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import asyncio
import json
import tempfile
import threading
import unittest

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "static"
CAPTURES = Path(tempfile.gettempdir()) / "cto-survey" / "pc-stage-captures"

SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "홍대표", "email": "rep@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}
CONVERSATION_ID = "conv_pc_stage"
USER_TEXT = "연결된 PC로 드라이브 확인"
SLOW_COPY = (
    "답변 준비가 늦어져 이번 요청은 완료하지 못했습니다. "
    "PC 작업 결과를 확인하지 못했습니다. 잠시 후 다시 시도해 주세요."
)
ERROR_CODE = "pc_dispatch_no_result_in_window"
DELAY_COPY = "응답이 평소보다 오래 걸리고 있어요"
FORBIDDEN = ("files_list", "claw.pc", "web_search", "tool_started", "tool_completed")


def _sse(*frames: tuple[str, dict]) -> bytes:
    return "".join(
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for event, data in frames
    ).encode("utf-8")


def _progress(kind: str, sequence: int, label: str) -> tuple[str, dict]:
    return ("progress", {"type": "progress", "kind": kind,
                         "sequence": sequence, "label": label})


def _frames_for(case: str) -> bytes:
    meta = ("meta", {"stream": True})
    done_ok = ("done", {"done": True, "turn_status": "complete",
                        "conversation_id": CONVERSATION_ID})
    answer = _progress("answer_started", 0, "답변을 만드는 중이에요")
    if case == "direct":
        return _sse(meta, _progress("answer_started", 1, "답변을 만드는 중이에요"),
                    ("delta", {"delta": "안녕하세요"}), done_ok)
    if case == "web":
        return _sse(
            meta,
            _progress("tool_started", 1, "웹 검색을 하는 중이에요"),
            _progress("tool_completed", 2, "웹 검색을 마쳤어요"),
            _progress("answer_started", 3, "답변을 만드는 중이에요"),
            ("delta", {"delta": "검색 결과입니다"}), done_ok,
        )
    if case == "pc":
        # PR1.1 (나): selection is preparation; completion replaces the row.
        return _sse(
            meta,
            _progress("tool_started", 1, "PC 작업을 준비하는 중이에요"),
            _progress("tool_completed", 2, "PC 작업을 마쳤어요"),
            _progress("answer_started", 3, "답변을 만드는 중이에요"),
            ("delta", {"delta": "D 드라이브 사용 가능"}), done_ok,
        )
    if case == "failed":
        # PR1.1 (나): a window that ended with no dispatch visible at the
        # check reads as an unconfirmed result; late work may still exist.
        return _sse(
            meta,
            _progress("tool_started", 1, "PC 작업을 준비하는 중이에요"),
            _progress("tool_failed", 2, "PC 작업 결과를 확인하지 못했어요"),
            ("delta", {"delta": SLOW_COPY}),
            ("done", {"done": True, "turn_status": "failed",
                      "error_code": ERROR_CODE,
                      "conversation_id": CONVERSATION_ID}),
        )
    # delay: 같은 직접 답변 프레임을 늦게 보낸다 (핸들러가 잔다).
    return _sse(meta, _progress("answer_started", 1, "답변을 만드는 중이에요"),
                ("delta", {"delta": "늦게 도착한 답변"}), done_ok)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args) -> None:
        pass


class PcStageCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = {"case": "direct", "delay": 0.0}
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

    def _submit(self, case: str, width: int, delay: float = 0.0):
        self.state["case"] = case
        self.state["delay"] = delay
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
          return {
            lifecycle: article.dataset.lifecycle || null,
            rows,
            heading: heading ? heading.textContent : null,
            open: disclosure ? disclosure.open : null,
            chipState: chip ? chip.dataset.turnStatus : null,
            text: article.innerText || '',
            retry: Boolean(article.querySelector('.error-box .retry-button')),
          };
        }""")

    def _capture(self, page, name: str) -> Path:
        CAPTURES.mkdir(parents=True, exist_ok=True)
        path = CAPTURES / f"{name}.png"
        page.screenshot(path=str(path), full_page=True)
        print(f"pc-stage capture[{name}]: {path}")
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

    def test_direct_turn_stage_order_and_completion_collapse(self):
        page = self._submit("direct", 1440)
        try:
            self._wait_completed(page)
            card = self._card(page)
            assert card["rows"] == [
                "요청을 전달했어요.", "요청을 접수했어요.", "답변을 만드는 중이에요",
            ], card
            assert card["heading"].startswith("작업 완료 · "), card
            assert card["open"] is False, card
            assert card["chipState"] == "complete", card
            assert card["retry"] is False, card
            self._assert_clean_copy(card)
            self._capture(page, "completed-1440")
            page.locator(".capability-kit-disclosure > summary").click()
            assert self._card(page)["open"] is True
        finally:
            page.context.close()

    def test_web_and_pc_turns_keep_stage_order(self):
        # PR1.1 (가): a completed stage replaces its started row, so one
        # stage is one row; the started wording no longer remains beside it.
        expectations = {
            "web": ["요청을 전달했어요.", "요청을 접수했어요.",
                    "웹 검색을 마쳤어요",
                    "답변을 만드는 중이에요"],
            "pc": ["요청을 전달했어요.", "요청을 접수했어요.",
                   "PC 작업을 마쳤어요",
                   "답변을 만드는 중이에요"],
        }
        for case, rows in expectations.items():
            with self.subTest(case=case):
                page = self._submit(case, 1440)
                try:
                    self._wait_completed(page)
                    card = self._card(page)
                    assert card["rows"] == rows, card
                    assert card["heading"].startswith("작업 완료 · "), card
                    assert card["open"] is False, card
                    self._assert_clean_copy(card)
                finally:
                    page.context.close()

    def test_failed_turn_card(self):
        for width in (1440, 360):
            with self.subTest(width=width):
                page = self._submit("failed", width)
                try:
                    page.wait_for_selector(".error-box .retry-button", timeout=15000)
                    card = self._card(page)
                    assert card["lifecycle"] == "failed", card
                    # PR1.1 (가)(나): the failed frame replaces the preparing
                    # row with the unconfirmed-result wording; one PC row remains.
                    assert card["rows"] == [
                        "요청을 전달했어요.", "요청을 접수했어요.",
                        "PC 작업 결과를 확인하지 못했어요",
                    ], card
                    assert card["heading"] == "AI 작업 상태", card
                    assert card["chipState"] == "failed", card
                    assert SLOW_COPY in card["text"], card
                    assert "PC가 응답하지 않습니다" not in card["text"], card
                    # PR1.1 (다): the internal reference code never renders.
                    assert ERROR_CODE not in card["text"], card
                    assert "참고 코드" not in card["text"], card
                    self._assert_clean_copy(card)
                    self._capture(page, f"failed-{width}")
                finally:
                    page.context.close()

    def test_delay_notice_appears_then_clears(self):
        # Async on purpose: a sync route handler that sleeps blocks the
        # Playwright driver loop, so no poll can observe the 15s window.
        # Own thread because pytest may already run an event loop here.
        errors: list[BaseException] = []

        def target() -> None:
            try:
                asyncio.run(self._delay_notice_async())
            except BaseException as exc:  # noqa: BLE001 - re-raised below
                errors.append(exc)

        thread = threading.Thread(target=target)
        thread.start()
        thread.join()
        if errors:
            raise errors[0]

    async def _delay_notice_async(self):
        from playwright.async_api import async_playwright

        async def route_handler(route):
            url = route.request.url
            path = url.split("?")[0]
            if path.endswith("/api/auth/status"):
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps(SIGNED_IN))
            elif path.endswith("/api/chat/stream"):
                await asyncio.sleep(20.0)
                await route.fulfill(status=200, content_type="text/event-stream",
                                    body=_frames_for("delay"))
            elif path.endswith("/api/conversations"):
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"ok": True, "conversations": [],
                                                     "has_more": False}))
            elif "/api/projects" in url:
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"ok": True, "projects": [], "has_more": False}))
            elif "/api/" in url:
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"ok": True}))
            else:
                await route.continue_()

        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            try:
                for width in (1440, 360):
                    with self.subTest(width=width):
                        context = await browser.new_context(
                            viewport={"width": width, "height": 950})
                        page = await context.new_page()
                        page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
                        await context.route("**/*", route_handler)
                        await page.goto(f"http://127.0.0.1:{self.port}/")
                        await page.wait_for_selector("#messageInput")
                        await page.wait_for_timeout(1200)
                        await page.locator("#messageInput").fill(USER_TEXT)
                        await page.locator("#sendButton").click()
                        await page.wait_for_function(
                            "() => { const a = [...document.querySelectorAll('.assistant-message')].pop();"
                            f" return a && (a.innerText || '').includes('{DELAY_COPY}'); }}",
                            timeout=25000,
                        )
                        waiting = await page.evaluate("""() => {
                          const a = [...document.querySelectorAll('.assistant-message')].pop();
                          const d = a.querySelector('.capability-kit-disclosure');
                          return { lifecycle: a.dataset.lifecycle, open: d ? d.open : null };
                        }""")
                        assert waiting["lifecycle"] == "streaming", waiting
                        assert waiting["open"] is True, waiting
                        CAPTURES.mkdir(parents=True, exist_ok=True)
                        path = CAPTURES / f"delayed-{width}.png"
                        await page.screenshot(path=str(path), full_page=True)
                        print(f"pc-stage capture[delayed-{width}]: {path}")
                        await page.wait_for_function(
                            "() => { const a = [...document.querySelectorAll('.assistant-message')].pop();"
                            " return a && a.dataset.lifecycle === 'completed'; }",
                            timeout=20000,
                        )
                        done_info = await page.evaluate("""() => {
                          const a = [...document.querySelectorAll('.assistant-message')].pop();
                          const d = a.querySelector('.capability-kit-disclosure');
                          const h = a.querySelector('.capability-kit-header > strong');
                          return {
                            open: d ? d.open : null,
                            heading: h ? h.textContent : null,
                            text: a.innerText || '',
                          };
                        }""")
                        assert DELAY_COPY not in done_info["text"], done_info
                        assert done_info["heading"].startswith("작업 완료 · "), done_info
                        assert "· 0초" not in done_info["heading"], done_info
                        assert done_info["open"] is False, done_info
                        for forbidden in FORBIDDEN:
                            assert forbidden not in done_info["text"], (forbidden, done_info)
                        path = CAPTURES / f"completed-{width}.png"
                        await page.screenshot(path=str(path), full_page=True)
                        print(f"pc-stage capture[completed-{width}]: {path}")
                        await context.close()
            finally:
                await browser.close()


if __name__ == "__main__":
    unittest.main()
