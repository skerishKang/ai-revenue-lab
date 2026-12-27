"""승인한 PC 일이 답을 보낸 뒤에 끝나도, 어떻게 끝났는지가 화면에 저절로 나온다.

채팅 길의 멈춤 신호, 승인 뒤의 답, 결과 묻기의 답은 모두 실제 서버 코드가 만든 것이다.
"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from _support.pc_tool_lanes import ASK, PAUSE, PcLanes, RUN
from padiem_ai_engine_client import PadiemAiEngineClientError

try:
    from playwright.sync_api import expect, sync_playwright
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


#: 엔진이 보내는 멈춤 그대로. 화면은 요구 종류와 사건 순서까지 맞아야 승인 단추를 보인다.
SHOWN_PAUSE = {
    "events": [{"event_id": f"evt_{at}", "run_id": "run_1", "trace_id": "trace_1", "app_id": "padiem-chat",
                "kind": kind, "sequence": at} for at, kind in enumerate(("run_started", "approval_paused"), 1)],
    "continuation_ref": PAUSE["continuation_ref"],
    "approval_pause": {**PAUSE["approval_pause"], "status": "paused", "requirement": "user_confirmation"},
}


def server_replies(monkeypatch, *, ended):
    """(멈춤 신호, 승인 뒤의 답, 아직 도는 중의 답, 끝난 뒤의 답)"""
    lanes = PcLanes(monkeypatch, script=(None, SHOWN_PAUSE))
    lanes.client.error = PadiemAiEngineClientError("upstream_timeout", "slow", retryable=True)
    lanes.client.on_approved = lanes.send_to_pc  # 명령은 나갔고 결과는 아직이다

    async def scenario():
        _status, frames = await lanes.frames("chat", pc_run_id=RUN)
        _status, resumed = await lanes.decide()
        waiting = await lanes.look_up()
        await lanes.finish_late(status=ended)
        lanes.db.execute("UPDATE oracle_mesh_dispatch SET expires_at='2026-01-01T00:00:00.000Z'")
        await lanes.look_up()  # 이 차례의 시간이 끝나 일이 닫힌다
        return frames[-1], resumed, waiting, await lanes.look_up()

    (name, pause), resumed, waiting, finished = asyncio.run(scenario())
    assert (name, resumed["pc_pending"], resumed["run_id"]) == ("orchestration_pause", True, RUN)
    assert waiting["status"] in ("pending", "running") and finished["status"] == "failed"
    assert "답은 만들지 못했어요" in finished["answer"] and "출력" not in finished["answer"]
    return pause, resumed, waiting, finished


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        pass


def _server():
    """브라우저가 막는 낮은 포트를 피해서 연다."""
    refused = []
    while True:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        if server.server_address[1] > 10080:
            for item in refused:
                item.server_close()
            return server
        refused.append(server)


class Screen:
    """승인 단추까지 온 화면. ``hold``면 승인의 답을 시험이 풀어 줄 때까지 붙잡는다."""

    def __init__(self, playwright, replies, port, *, hold=False):
        self.pause, self.resumed, waiting, self.finished = replies
        self.looks, self.asked, self.errors = iter([waiting]), [], []
        self.hold, self.held = hold, None
        context = playwright.chromium.launch().new_context(viewport={"width": 1440, "height": 900})
        context.route("**/*", self._reply)
        self.page = context.new_page()
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(f"http://127.0.0.1:{port}/")
        self.page.wait_for_selector("#messageInput")
        self.page.wait_for_timeout(1000)
        self.page.locator("#messageInput").fill(ASK)
        self.page.locator("#sendButton").click()
        self.article = self.page.locator(".assistant-message")
        expect(self.article).to_have_attribute("data-lifecycle", "approval_paused", timeout=15000)
        self.button = self.article.get_by_role("button", name="계속", exact=True)
        self.button.click(timeout=5000)

    def _reply(self, route):
        path = route.request.url.split("?")[0]
        if "/api/" not in path:
            return route.continue_()
        name = path.split("/api/")[1]
        status, body = 200, {"ok": True, "projects": [], "conversations": [], "runs": [], "has_more": False}
        if name == "auth/status":
            body = SIGNED_IN
        elif name == "orchestration/status":
            body = {"orchestration_ready": True, "authenticated": True}
        elif name in ("chat/stream", "orchestration/resume"):
            self.asked.append(name)
            if name == "chat/stream":
                return route.fulfill(status=200, content_type="text/event-stream", body=(
                    "event: orchestration_pause\ndata: " + json.dumps(self.pause) + "\n\n"))
            if self.hold:
                self.held = route
                return None
            body = self.resumed
        elif name == f"claw/runs/{RUN}/pending-result":
            self.asked.append("look")
            body = {"ok": True, "result": next(self.looks, self.finished)}
        return route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


@pytest.fixture
def port():
    server = _server()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


# 보내기가 채팅 스트림 직행으로 바뀌어 시작 주소는 더 이상 묻지 않는다.
SENT = ["chat/stream", "orchestration/resume"]


@pytest.mark.parametrize("ended", ["completed", "failed"])
def test_a_result_that_arrives_after_the_approval_shows_by_itself(monkeypatch, port, ended):
    replies = server_replies(monkeypatch, ended=ended)
    with sync_playwright() as playwright:
        screen = Screen(playwright, replies, port)
        article, still_working = screen.article, screen.resumed["answer"]
        expect(article.get_by_text(still_working, exact=True)).to_be_visible()
        expect(article).to_have_attribute("data-lifecycle", "streaming")  # 아직 끝났다고 하지 않는다
        assert screen.button.count() == 0 and "확인 대기 중" not in article.inner_text()
        # 엔진의 답은 오지 않았다. PC의 원문 대신 어디까지 했는지가 나온다.
        expect(article).to_have_attribute("data-lifecycle", "failed", timeout=15000)
        expect(article.get_by_text(screen.finished["answer"], exact=True)).to_be_visible()
        assert article.get_by_text(still_working, exact=True).count() == 0
        assert (screen.errors, screen.asked) == ([], [*SENT, "look", "look"])


def test_a_member_who_moved_to_a_new_chat_is_not_pulled_back(monkeypatch, port):
    replies = server_replies(monkeypatch, ended="completed")
    with sync_playwright() as playwright:
        screen = Screen(playwright, replies, port, hold=True)
        screen.page.wait_for_timeout(200)
        screen.page.locator("#newChatButton").click()
        expect(screen.article).to_have_count(0)
        screen.held.fulfill(status=200, content_type="application/json", body=json.dumps(screen.resumed))
        screen.page.wait_for_timeout(2500)  # 첫 묻기는 2초 뒤다
        assert screen.page.evaluate("window.PadiemChatConversationState.getConversationId()") is None
        assert (screen.errors, screen.asked) == ([], SENT)
