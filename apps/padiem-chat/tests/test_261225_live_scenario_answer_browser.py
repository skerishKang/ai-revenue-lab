"""라이브 점검이 409를 지나 채팅 길의 답까지 보고 판정한다. 운영에는 접속하지 않는다."""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from live_scenarios.test_live_scenarios import _send_question

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="Playwright not installed")

STATIC = Path(__file__).resolve().parents[1] / "static"
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "검증 사용자", "email": "verify@example.com"},
    "history_ready": True, "project_files_ready": True,
    "shared_login_enabled": True, "shared_session_present": True,
}
SAID = ("delta", {"delta": "안녕하세요"})


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        pass


@pytest.fixture(scope="module")
def origin():
    """브라우저가 막는 낮은 포트를 피해서 연다."""
    refused = []
    while (server := ThreadingHTTPServer(("127.0.0.1", 0), _Handler)).server_address[1] <= 10080:
        refused.append(server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    for item in (server, *refused):
        item.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        opened = playwright.chromium.launch()
        yield opened
        opened.close()


def ask(browser, origin, chat):
    """화면을 열고 라이브 점검의 질문 단계를 그대로 돌린다."""
    asked: list[str] = []

    def reply(route):
        path = route.request.url.split("?")[0]
        if "/api/" not in path:
            return route.continue_()
        name, found = path.split("/api/")[1], None
        if name == "chat/stream":
            # 보내기가 채팅 스트림 직행으로 바뀌어 이 길만 관찰한다.
            asked.append(name)
            found = chat
            if isinstance(found, list):
                return route.fulfill(status=200, content_type="text/event-stream", body="".join(
                    f"event: {kind}\ndata: {json.dumps(value)}\n\n" for kind, value in found))
        status, body = found or (200, {
            "auth/status": SIGNED_IN,
        }.get(name, {"ok": True, "projects": [], "conversations": [], "runs": [], "has_more": False}))
        return route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    context = browser.new_context(viewport={"width": 1440, "height": 900})
    try:
        context.route("**/*", reply)
        page = context.new_page()
        page.goto(origin + "/")
        page.wait_for_selector("#messageInput")
        page.wait_for_timeout(800)
        return _send_question(SimpleNamespace(page=page), origin, "안녕하세요"), asked
    finally:
        context.close()


def test_the_answer_on_the_chat_lane_is_what_passes(browser, origin):
    response, asked = ask(browser, origin, [SAID, ("done", {"done": True})])
    assert (response.status, response.url) == (200, origin + "/api/chat/stream")
    assert asked == ["chat/stream"]


BROKEN = {
    "채팅 길이 5xx": ((503, {"error": {"code": "upstream_error"}}), "HTTP 503"),
    "채팅 길이 거절": ((403, {"error": {"code": "tier_not_available"}}), "HTTP 403"),
    "오류로 끝남": ([SAID, ("error", {"error": {"code": "stream_error"}})], "answer ended as failed"),
}


@pytest.mark.parametrize(("chat", "reason"), BROKEN.values(), ids=["5xx", "refused", "error"])
def test_a_broken_chat_stream_fails(browser, origin, chat, reason):
    with pytest.raises(AssertionError, match=reason):
        ask(browser, origin, chat)


def test_a_login_refusal_on_chat_stream_is_not_skipped(browser, origin):
    # 보내기가 채팅 스트림 직행이 되어 거절도 이 길에서 바로 판정한다.
    with pytest.raises(AssertionError, match="HTTP 401"):
        ask(browser, origin, (401, {"error": {"code": "unauthorized"}}))
