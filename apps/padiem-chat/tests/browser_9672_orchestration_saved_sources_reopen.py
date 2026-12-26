"""#9672 실제 채팅 SSE 응답의 출처가 대화를 다시 열어도 남는다.
1. 전송 → 실시간 답 아래 출처 목록(접힌 요약)이 보인다.
2. 새로고침해 저장된 대화를 다시 열면 같은 개수의 출처가 다시 보인다.
3. 출처 요약을 펼칠 수 있다.
"""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
import asyncio
import json
import threading
import unittest

from playwright.sync_api import sync_playwright
from _support.pc_http_boundary import RecordingModel, chat_request, sse_frames, stream_body
from app import chat_pc_drive as lane
from app import chat_routes as routes
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from _support.b66_conversation_isolation import (
    D1Sqlite,
    MIGRATIONS,
    OWNER,
    setup_database,
)

STATIC = Path(__file__).resolve().parents[1] / "static"
USER_TEXT = "서울 오늘 미세먼지 어때?"
ANSWER_TEXT = "서울 미세먼지는 [1] 보통, 부산은 [2] 좋음이었습니다."
EVIDENCE = [
    {"url": "https://air.example/seoul", "title": "서울 대기질",
     "retrieved_at": "2026-12-12T00:00:00Z"},
    {"url": "https://air.example/busan", "title": "부산 대기질",
     "retrieved_at": "2026-12-12T01:00:00Z"},
]
SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "홍대표", "email": "rep@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}


class _FakeAutoGrounding:
    async def prepare(self, messages, *, skill, additional_system_context=None,
                      explicit_search=False, util_scope=None):
        from padiem_ai_core.contracts import Evidence

        prepared = SimpleNamespace(
            context="웹 근거 사용 규칙\n[1] [2]",
            evidence=[
                Evidence(id=f"ev_{i}", title=item["title"], url=item["url"],
                         snippet="요약", retrieved_at=item["retrieved_at"],
                         provider="tinyfish", source_type="search")
                for i, item in enumerate(EVIDENCE, 1)
            ],
        )
        return SimpleNamespace(prepared=prepared)


async def _no_pc_lane(*args, **kwargs):
    return None


def _run_sync(awaitable_factory):
    """Playwright 동기 라우트 핸들러(실행 중인 루프) 밖의 새 루프에서 코루틴 실행."""
    box: dict[str, object] = {}

    def target() -> None:
        try:
            box["value"] = asyncio.run(awaitable_factory())
        except BaseException as exc:  # noqa: BLE001 - 시험 스레드 경계로 그대로 전달
            box["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box.get("value")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args) -> None:
        pass


class OrchestrationSavedSourcesReopen(unittest.TestCase):
    def test_sources_survive_reopen_over_chat_stream(self):
        routes.auth_ready = lambda request: True  # noqa: SLF001
        routes.current_user_id = lambda request: OWNER  # noqa: SLF001
        lane.auth_ready = lambda request: True  # noqa: SLF001
        lane.current_user_id = lambda request: OWNER  # noqa: SLF001
        lane.execute_chat_pc_drive_lane = _no_pc_lane  # noqa: SLF001

        db = setup_database()
        db.executescript((MIGRATIONS / "168_messages_sources.sql").read_text(encoding="utf8"))
        store = D1HistoryStore(D1Sqlite(db))
        grounding = _FakeAutoGrounding()
        captured: dict[str, str] = {}

        async def chat_body(post_data):
            request = chat_request(json.loads(post_data), store, RecordingModel(ANSWER_TEXT))
            request.app.state.auto_grounding = grounding
            return await stream_body(request)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def route_handler(route):
            url = route.request.url
            path = url.split("?")[0]
            if path.endswith("/api/auth/status"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(SIGNED_IN))
            elif path.endswith("/api/chat/stream"):
                status, body = _run_sync(lambda: chat_body(route.request.post_data))
                if status != 200:
                    route.fulfill(status=status, content_type="application/json", body=body)
                else:
                    event, data = sse_frames(body)[-1]
                    assert event == "done", body
                    captured["conversation_id"] = data["conversation_id"]
                    route.fulfill(status=200, content_type="text/event-stream", body=body)
            elif "/api/conversations/" in path:
                detail = _run_sync(lambda: store.get_conversation(
                    OWNER, captured["conversation_id"],
                    product_scope=PRODUCT_SCOPE_CHAT,
                ))
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(
                                  {"ok": True, "conversation": detail},
                                  ensure_ascii=False))
            elif path.endswith("/api/conversations"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "conversations": [
                                  {"id": captured.get("conversation_id", ""),
                                   "title": USER_TEXT,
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
                page.set_default_timeout(20000)
                page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
                context.route("**/*", route_handler)
                page.goto(f"http://127.0.0.1:{port}/")
                page.wait_for_selector("#messageInput")
                page.wait_for_timeout(1200)

                # 1) 전송 → 채팅 스트림 답의 출처가 접힌 목록으로 보인다
                page.locator("#messageInput").fill(USER_TEXT)
                page.locator("#sendButton").click()
                page.wait_for_selector(
                    ".answer-sources .answer-source-item",
                    state="attached", timeout=20000,
                )
                live_count = page.locator(
                    ".answer-sources .answer-source-item",
                ).count()
                assert live_count == len(EVIDENCE), "live answer shows both sources"

                # 2) 새로고침 → 저장된 대화를 열면 같은 개수의 출처가 다시 보인다
                page.reload()
                page.wait_for_selector("#messageInput")
                page.wait_for_selector(
                    "#historyList .recent-item.history-item", timeout=20000,
                )
                page.evaluate("""() => {
                  document.getElementById("historyList")
                    .querySelector(".recent-item.history-item")?.click();
                }""")
                page.wait_for_selector(
                    ".answer-sources .answer-source-item",
                    state="attached", timeout=20000,
                )
                reopened_count = page.locator(
                    ".answer-sources .answer-source-item",
                ).count()
                assert reopened_count == live_count, \
                    "reopened answer keeps the same sources"

                # 3) 출처 요약을 펼칠 수 있다
                page.locator(".answer-sources-toggle").first.click()
                page.wait_for_function(
                    "() => document.querySelector('.answer-sources-toggle')"
                    "?.getAttribute('aria-expanded') === 'true'",
                    timeout=20000,
                )
                browser.close()
        finally:
            httpd.shutdown()
            db.close()


if __name__ == "__main__":
    unittest.main()
