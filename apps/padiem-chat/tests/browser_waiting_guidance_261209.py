"""긴 답 대기 안내 (#9652, 실제 브라우저).

질문을 보내고 첫 글자가 오기 전까지 상태 카드 머리글이 시간에 따라
짧은 문구로 바뀐다: 0초 "답을 준비하고 있어요", 약 8초 "생각하고 있어요",
약 20초 "조금 더 걸리고 있어요". 서버가 대체 후보로 다시 시도한다는
진행 프레임을 보내면 "다른 모델로 다시 시도하고 있어요"로 바뀐다.
첫 글자가 오면 문구는 바로 사라진다. 움직임 줄이기 설정에서도
문구는 그대로 보인다. 가짜 스트림은 로컬 서버가 지연을 두고 보낸다.
"""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import threading
import time
import unittest

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "static"

SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "시험 사용자", "email": "tester@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}
CONVERSATION_ID = "conv_waiting_guidance"
USER_TEXT = "긴 답이 걸리는 질문"
ANSWER_TEXT = "준비된 답변"
PHRASE_PREPARING = "답을 준비하고 있어요"
PHRASE_THINKING = "생각하고 있어요"
PHRASE_LONGER = "조금 더 걸리고 있어요"
PHRASE_RETRY = "다른 모델로 다시 시도하고 있어요"


def _sse(*frames):
    return "".join(
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for event, data in frames
    ).encode("utf-8")


def _progress(kind, sequence, label):
    return ("progress", {"type": "progress", "kind": kind,
                         "sequence": sequence, "label": label})


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass

    def do_POST(self):
        if not self.path.split("?")[0].endswith("/api/chat/stream"):
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        cfg = getattr(self.server, "waiting_cfg", None) or {}
        delay = float(cfg.get("delay", 0))
        retry_at = cfg.get("retry_at")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        started = time.monotonic()
        try:
            self.wfile.write(_sse(("meta", {"stream": True})))
            self.wfile.flush()
            if retry_at is not None:
                remaining = retry_at - (time.monotonic() - started)
                if remaining > 0:
                    time.sleep(remaining)
                self.wfile.write(_sse(
                    _progress("retry_started", 1, "다시 시도하는 중이에요")))
                self.wfile.flush()
            remaining = delay - (time.monotonic() - started)
            if remaining > 0:
                time.sleep(remaining)
            self.wfile.write(_sse(
                _progress("answer_started", 2, "답변을 만드는 중이에요"),
                ("delta", {"delta": ANSWER_TEXT}),
                ("done", {"done": True, "turn_status": "complete",
                          "conversation_id": CONVERSATION_ID}),
            ))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


class WaitingGuidance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.httpd.waiting_cfg = {"delay": 0}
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
        if path.endswith("/api/chat/stream"):
            route.continue_()
        elif path.endswith("/api/auth/status"):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(SIGNED_IN))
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

    def _submit(self, cfg, reduced_motion=False):
        self.httpd.waiting_cfg = cfg
        context = self.browser.new_context(
            viewport={"width": 1440, "height": 950},
            reduced_motion="reduce" if reduced_motion else "no-preference",
        )
        page = context.new_page()
        page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
        context.route("**/*", self._route_handler)
        page.goto(f"http://127.0.0.1:{self.port}/")
        page.wait_for_selector("#messageInput")
        page.wait_for_timeout(1200)
        page.locator("#messageInput").fill(USER_TEXT)
        page.locator("#sendButton").click()
        return page

    def _header_text(self, page):
        return page.evaluate("""() => {
          const articles = [...document.querySelectorAll('.assistant-message')];
          const article = articles[articles.length - 1];
          if (!article) return null;
          const head = article.querySelector('.capability-current');
          return head ? (head.textContent || '').trim() : null;
        }""")

    def _wait_header(self, page, phrase, timeout_ms):
        page.wait_for_function(
            """(label) => {
              const a = [...document.querySelectorAll('.assistant-message')].pop();
              const head = a && a.querySelector('.capability-current');
              return Boolean(head && (head.textContent || '').includes(label));
            }""",
            arg=phrase,
            timeout=timeout_ms,
        )

    def _wait_completed_with_answer(self, page):
        page.wait_for_function(
            """(label) => {
              const a = [...document.querySelectorAll('.assistant-message')].pop();
              return a && a.dataset.lifecycle === 'completed'
                && (a.innerText || '').includes(label);
            }""",
            arg=ANSWER_TEXT,
            timeout=20000,
        )

    def test_zero_delay_shows_preparing_then_clears(self):
        # At zero delay the phrase lives only until the first delta, so an
        # in-page observer records every header text from before the send.
        self.httpd.waiting_cfg = {"delay": 0}
        context = self.browser.new_context(viewport={"width": 1440, "height": 950})
        page = context.new_page()
        page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
        context.route("**/*", self._route_handler)
        try:
            page.goto(f"http://127.0.0.1:{self.port}/")
            page.wait_for_selector("#messageInput")
            page.wait_for_timeout(1200)
            page.evaluate("""() => {
              window.__seenHeaders = [];
              const record = () => {
                const a = [...document.querySelectorAll('.assistant-message')].pop();
                const head = a && a.querySelector('.capability-current');
                const text = head ? (head.textContent || '').trim() : '';
                const seen = window.__seenHeaders;
                if (text && seen[seen.length - 1] !== text) seen.push(text);
              };
              new MutationObserver(record).observe(document.body, {
                subtree: true, childList: true, characterData: true});
              record();
            }""")
            page.locator("#messageInput").fill(USER_TEXT)
            page.locator("#sendButton").click()
            self._wait_completed_with_answer(page)
            seen = page.evaluate("() => (window.__seenHeaders || []).join('\\n')")
            assert PHRASE_PREPARING in seen, seen
            assert PHRASE_PREPARING not in (self._header_text(page) or "")
        finally:
            context.close()

    def test_ten_seconds_reaches_thinking_then_clears(self):
        page = self._submit({"delay": 10})
        try:
            self._wait_header(page, PHRASE_PREPARING, 8000)
            self._wait_header(page, PHRASE_THINKING, 15000)
            self._wait_completed_with_answer(page)
            assert PHRASE_THINKING not in (self._header_text(page) or "")
        finally:
            page.context.close()

    def test_twenty_five_seconds_reaches_longer_then_clears(self):
        page = self._submit({"delay": 25})
        try:
            self._wait_header(page, PHRASE_PREPARING, 8000)
            self._wait_header(page, PHRASE_THINKING, 15000)
            self._wait_header(page, PHRASE_LONGER, 20000)
            self._wait_completed_with_answer(page)
            assert PHRASE_LONGER not in (self._header_text(page) or "")
        finally:
            page.context.close()

    def test_retry_event_switches_phrase(self):
        page = self._submit({"delay": 7, "retry_at": 3})
        try:
            self._wait_header(page, PHRASE_RETRY, 12000)
            self._wait_completed_with_answer(page)
            assert PHRASE_RETRY not in (self._header_text(page) or "")
        finally:
            page.context.close()

    def test_reduced_motion_still_shows_phrase(self):
        page = self._submit({"delay": 12}, reduced_motion=True)
        try:
            self._wait_header(page, PHRASE_THINKING, 15000)
            visible = page.evaluate("""() => {
              const a = [...document.querySelectorAll('.assistant-message')].pop();
              const head = a && a.querySelector('.capability-current');
              return Boolean(head) && head.checkVisibility()
                && (head.textContent || '').includes('생각하고 있어요');
            }""")
            assert visible is True
        finally:
            page.context.close()


if __name__ == "__main__":
    unittest.main()
