"""#9672 후속: 실제 화면 경로(/api/orchestration)로 받은 출처가 다시 열어도 남는지.

브라우저 시험이지만 전송은 가짜로 때우지 않는다: /api/orchestration 가로채기는
실제 api_orchestration 핸들러(가짜 브리지·가짜 근거 서비스·실제 sqlite 저장소)를
돌려 받은 JSON을 그대로 돌려주고, 대화 상세도 실제 저장소에서 읽어 돌려준다.
그래서 저장 경로가 출처를 빠뜨리면 다시 연 답에서 출처가 사라져 실패한다.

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
from starlette.requests import Request

from app import chat_pc_drive as lane
from app import orchestration_routes as routes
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


class _Bridge:
    def _result(self, fields):
        return SimpleNamespace(
            orchestration={"status": "completed"},
            answer=ANSWER_TEXT,
            decision_status="completed",
            user_text=fields["user_text"],
            conversation_id=None,
        )

    async def start(self, **fields):
        return self._result(fields)

    async def start_stream(self, **fields):
        yield {"text_delta": {"delta": ANSWER_TEXT}}
        yield {"result": self._result(fields)}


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
    def test_sources_survive_reopen_over_orchestration_lane(self):
        routes._bridge = lambda request: _Bridge()  # noqa: SLF001 - 시험 대역
        routes.auth_ready = lambda request: True  # noqa: SLF001
        routes.current_user_id = lambda request: OWNER  # noqa: SLF001
        lane.auth_ready = lambda request: True  # noqa: SLF001
        lane.current_user_id = lambda request: OWNER  # noqa: SLF001
        lane.execute_chat_pc_drive_lane = _no_pc_lane  # noqa: SLF001

        db = setup_database()
        db.executescript((MIGRATIONS / "168_messages_sources.sql").read_text(encoding="utf8"))
        store = D1HistoryStore(D1Sqlite(db))
        bridge = _Bridge()
        grounding = _FakeAutoGrounding()
        captured: dict[str, str] = {}

        def orchestration_body(post_data: bytes) -> tuple[int, bytes]:
            request = Request({
                "type": "http",
                "method": "POST",
                "path": "/api/orchestration",
                "headers": [(b"content-type", b"application/json")],
            })
            request.scope["app"] = SimpleNamespace(
                state=SimpleNamespace(
                    orchestration_bridge=bridge,
                    history_store=store,
                    usage_gate_enforced=False,
                    usage_gate=None,
                    b66_member_admin_store=SimpleNamespace(
                        is_admin=False, runtime_access=None,
                    ),
                    settings=SimpleNamespace(runtime_mode="mock"),
                    auto_grounding=grounding,
                )
            )
            request._body = post_data
            response = _run_sync(lambda: routes.api_orchestration(request))
            return response.status_code, response.body

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def route_handler(route):
            url = route.request.url
            path = url.split("?")[0]
            if path.endswith("/api/orchestration/status"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"orchestration_ready": True,
                                               "authenticated": True}))
            elif path.endswith("/api/auth/status"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(SIGNED_IN))
            elif path.endswith("/api/chat/stream"):
                # 보내기가 채팅 스트림 직행으로 바뀌어, 실제 저장 핸들러가 만든 답을
                # 그대로 SSE delta/done 프레임에 실어 화면에 보낸다.
                status, body = orchestration_body(
                    (route.request.post_data or "").encode("utf-8"),
                )
                if status != 200:
                    route.fulfill(status=status, content_type="application/json", body=body)
                else:
                    data = json.loads(body)
                    captured["conversation_id"] = data["conversation_id"]
                    frames = [
                        ("delta", {"delta": data["answer"]}),
                        ("done", {**data, "done": True}),
                    ]
                    route.fulfill(status=200, content_type="text/event-stream", body="".join(
                        f"event: {name}\ndata: {json.dumps(value, ensure_ascii=False)}\n\n"
                        for name, value in frames))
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
