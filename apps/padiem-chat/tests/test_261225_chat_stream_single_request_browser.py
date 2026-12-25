"""#261225: 한 번 누르면 답 요청이 한 번만 나간다 (실제 브라우저·headless).

보내기, 다시 만들기, 편집, 파일 붙임, PC 명령 질문, 중지를 실제 화면에서 누르고
호출 수를 센다. 닫힌 작업 길(/api/orchestration, /api/orchestration/status)은 부르지
않는다. 파일 붙임은 기존 계약대로 완성 JSON(/api/chat) 한 번이고, 나머지는
/api/chat/stream 한 번이다.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="Playwright not installed")
STATIC = Path(__file__).resolve().parents[1] / "static"
CONVERSATION_ID = "conv_261225_single"
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "검증 사용자", "email": "browser-fixture@example.test"},
    "history_ready": True, "project_files_ready": False,
    "shared_login_enabled": True, "shared_session_present": True,
    "account_skill_reference": {"auto_reference_enabled": False, "has_saved_skills": False},
}


def _sse(frames):
    return "".join(
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for event, data in frames
    ).encode("utf-8")


def _server():
    state = {
        "streams": [], "completed": [], "orchestration": 0,
        "orchestration_status": 0, "skill_queries": 0,
    }

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)

        def log_message(self, *_args):
            pass

        def _json(self, status, data):
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                return json.loads(raw.decode("utf-8"))
            except ValueError:
                return {}

        def _hold_stream(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                self.wfile.write(_sse([
                    ("meta", {"stream": True}),
                    ("delta", {"delta": "부분 답"}),
                ]))
                self.wfile.flush()
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    time.sleep(0.1)
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def _answer_stream(self, text):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(_sse([
                ("meta", {"stream": True}),
                ("delta", {"delta": f"답변: {text}"}),
                ("done", {
                    "done": True, "answer": f"답변: {text}",
                    "conversation_id": CONVERSATION_ID, "turn_status": "complete",
                }),
            ]))
            self.wfile.flush()

        def do_GET(self):
            parsed = urlsplit(self.path)
            path, query = parsed.path, parse_qs(parsed.query)
            if path == "/api/auth/status":
                return self._json(200, SIGNED_IN)
            if path == "/api/orchestration/status":
                state["orchestration_status"] += 1
                return self._json(200, {"orchestration_ready": True, "authenticated": True})
            if path == "/api/claw/skills":
                if "query" in query:
                    state["skill_queries"] += 1
                return self._json(200, {
                    "ok": True, "mode": "none", "matches": [], "selected": None,
                    "skills": [], "next_cursor": None,
                    "auto_reference_enabled": False, "has_saved_skills": False,
                })
            if path == "/health":
                return self._json(200, {"ok": True, "history": True, "mode": "mock"})
            if path.startswith("/api/"):
                return self._json(200, {
                    "ok": True, "projects": [], "conversations": [], "list": [],
                    "items": [], "providers": [], "credentials": [], "has_more": False,
                })
            return super().do_GET()

        def do_POST(self):
            path = urlsplit(self.path).path
            body = self._body()
            if path == "/api/orchestration":
                state["orchestration"] += 1
                return self._json(409, {"error": {
                    "code": "orchestration_not_applicable", "message": "x"}})
            if path == "/api/orchestration/cancel":
                return self._json(200, {"ok": True})
            if path == "/api/chat/stream":
                state["streams"].append(body)
                text = ""
                for item in body.get("messages") or []:
                    if item.get("role") == "user" and isinstance(item.get("content"), str):
                        text = item["content"]
                if "중지 시험" in text:
                    return self._hold_stream()
                return self._answer_stream(text)
            if path == "/api/chat":
                state["completed"].append(body)
                return self._json(200, {
                    "ok": True, "answer": "첨부 답변입니다",
                    "conversation_id": CONVERSATION_ID, "turn_status": "complete",
                })
            return self._json(200, {"ok": True})

    refused = []
    while True:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        if server.server_address[1] > 10080:
            for item in refused:
                item.server_close()
            break
        refused.append(server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


@pytest.fixture
def live():
    server, state = _server()
    try:
        yield SimpleNamespace(base=f"http://127.0.0.1:{server.server_address[1]}", state=state)
    finally:
        server.shutdown()
        server.server_close()


def _wait_for(predicate, page, timeout=15):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition was not reached in time"
        page.wait_for_timeout(50)


def _open(playwright, live):
    browser = playwright.chromium.launch()
    context = browser.new_context(viewport={"width": 1440, "height": 950})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(live.base + "/")
    page.wait_for_selector("#messageInput")
    page.wait_for_timeout(900)
    return browser, page, errors


def test_one_click_sends_one_answer_request_for_each_action(live, tmp_path):
    attachment = tmp_path / "sample.txt"
    attachment.write_text("붙임 시험 문서\n", encoding="utf-8")
    with sync_playwright() as playwright:
        browser, page, errors = _open(playwright, live)
        try:
            # 1) 보내기 → /api/chat/stream 한 번
            page.locator("#messageInput").fill("첫 질문입니다")
            page.locator("#sendButton").click()
            _wait_for(lambda: len(live.state["streams"]) == 1, page)
            page.wait_for_selector(".assistant-message[data-lifecycle='completed']")
            page.wait_for_timeout(250)
            assert len(live.state["streams"]) == 1

            # 2) 다시 만들기 → 추가 /api/chat/stream 한 번
            page.locator(".assistant-message .answer-regenerate").last.click()
            _wait_for(lambda: len(live.state["streams"]) == 2, page)
            page.wait_for_timeout(300)
            assert len(live.state["streams"]) == 2

            # 3) 편집 → 고친 질문 보내기 → 추가 /api/chat/stream 한 번
            page.locator(".user-message .user-action-edit").last.click()
            assert page.locator("#messageInput").input_value() == "첫 질문입니다"
            page.locator("#messageInput").fill("편집한 질문입니다")
            page.locator("#sendButton").click()
            _wait_for(lambda: len(live.state["streams"]) == 3, page)
            page.wait_for_timeout(300)
            assert len(live.state["streams"]) == 3

            # 4) 파일 붙임 → 기존 계약대로 완성 JSON(/api/chat) 한 번, 스트림 중복 없음
            page.locator("#attachmentFileInput").set_input_files(str(attachment))
            page.locator("#attachmentChipList").get_by_text("sample.txt").wait_for(
                state="visible", timeout=10000)
            page.locator("#messageInput").fill("붙인 문서를 요약해 줘")
            page.locator("#sendButton").click()
            _wait_for(lambda: len(live.state["completed"]) == 1, page)
            page.wait_for_timeout(300)
            assert len(live.state["completed"]) == 1
            assert len(live.state["streams"]) == 3

            # 5) PC 명령 질문 → 추가 /api/chat/stream 한 번
            page.locator("#messageInput").fill("내 PC에서 whoami 실행해")
            page.locator("#sendButton").click()
            _wait_for(lambda: len(live.state["streams"]) == 4, page)
            page.wait_for_timeout(300)
            assert len(live.state["streams"]) == 4
            assert "whoami" in str(live.state["streams"][-1].get("messages"))

            assert live.state["orchestration"] == 0
            assert live.state["orchestration_status"] == 0
            assert live.state["skill_queries"] == 0
            assert errors == []
        finally:
            browser.close()


def test_stop_aborts_without_a_second_chat_stream_request(live):
    with sync_playwright() as playwright:
        browser, page, errors = _open(playwright, live)
        try:
            page.locator("#messageInput").fill("중지 시험 질문")
            page.locator("#sendButton").click()
            page.wait_for_function(
                "() => (document.getElementById('messageList')?.innerText || '').includes('부분 답')",
                timeout=10000)
            page.wait_for_selector("#cancelStreamButton:not([hidden])", timeout=10000)
            page.locator("#cancelStreamButton").click()
            page.wait_for_function(
                "() => document.getElementById('cancelStreamButton')?.hidden === true",
                timeout=10000)
            page.wait_for_timeout(400)
            assert len(live.state["streams"]) == 1
            assert live.state["orchestration"] == 0
            assert live.state["orchestration_status"] == 0
            assert errors == []
        finally:
            browser.close()
