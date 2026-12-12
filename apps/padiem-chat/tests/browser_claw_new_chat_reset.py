"""Claw 화면에서 "새 채팅"을 눌러도 대화가 새로 시작하는지 (실제 브라우저).

Chat 화면에서는 "새 채팅"이 대화 id와 메시지를 비워 다음 질문이 새 대화로
저장된다. Claw 화면에서는 화면만 Chat으로 바꾸고 끝나서 id·메시지가 남아
다음 질문이 기존 대화에 이어 붙었고, 새 대화가 생기지 않아 최근 목록에도
보이지 않았다. 계약:

1. Claw 화면에서 기존 대화를 연 상태로 "새 채팅"을 누르면 Chat 화면으로
   옮기되 대화는 새로 시작한다(대화 id가 비어 있다).
2. 이어서 보낸 질문의 요청에는 대화 id가 없고 기존 메시지도 실리지 않으며,
   새 대화가 만들어지고 기존 대화는 변하지 않는다.
3. 새로고침 뒤 최근 목록 맨 위에는 새 대화가 보인다.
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
OLD_ID = "conv_old_newchat"
OLD_Q = "기존 대화 첫 질문"
OLD_A = "기존 대화 첫 답"
NEW_Q = "새 채팅 뒤 첫 질문"
NEW_A = "새 답"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args) -> None:
        pass


class ClawNewChatReset(unittest.TestCase):
    def test_new_chat_on_claw_screen_starts_a_fresh_conversation(self):
        # 가짜 서버 저장소: 목록은 최신 대화가 맨 위 순서로 돌려준다.
        conversations = [{
            "id": OLD_ID, "title": OLD_Q, "project_id": None,
            "messages": [{"role": "user", "content": OLD_Q},
                         {"role": "assistant", "content": OLD_A}],
        }]
        captured: list[dict] = []
        counter = {"n": 0}

        def apply_turn(payload: dict) -> str:
            captured.append(payload)
            cid = payload.get("conversation_id")
            conv = next((c for c in conversations if c["id"] == cid), None)
            if conv is None:
                counter["n"] += 1
                cid = f"conv_new_{counter['n']}"
                last_user = next(
                    (m["content"] for m in reversed(payload.get("messages") or [])
                     if m.get("role") == "user"), "?")
                conv = {"id": cid, "title": last_user, "project_id": None, "messages": []}
                conversations.insert(0, conv)
            last_user = next(
                (m["content"] for m in reversed(payload.get("messages") or [])
                 if m.get("role") == "user"), "?")
            conv["messages"].append({"role": "user", "content": last_user})
            conv["messages"].append({"role": "assistant", "content": NEW_A})
            return cid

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
            elif path.endswith("/api/orchestration"):
                cid = apply_turn(json.loads(route.request.post_data or "{}"))
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "orchestration": {"status": "completed"}, "answer": NEW_A,
                    "decision_status": "completed", "conversation_id": cid},
                    ensure_ascii=False))
            elif path.endswith("/api/chat/stream"):
                cid = apply_turn(json.loads(route.request.post_data or "{}"))
                body = (
                    f"event: delta\ndata: {json.dumps({'delta': NEW_A}, ensure_ascii=False)}\n\n"
                    f"event: done\ndata: {json.dumps({'done': True, 'conversation_id': cid})}\n\n"
                ).encode("utf-8")
                route.fulfill(status=200, content_type="text/event-stream", body=body)
            elif path.endswith("/api/conversations"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "conversations": [
                                  {"id": c["id"], "title": c["title"],
                                   "updated_at": "2026-12-12"} for c in conversations],
                                  "has_more": False}, ensure_ascii=False))
            elif "/api/conversations/" in path:
                cid = path.rsplit("/", 1)[1]
                conv = next((c for c in conversations if c["id"] == cid), None)
                if conv is None:
                    route.fulfill(status=404, content_type="application/json",
                                  body=json.dumps({"error": "not found"}))
                else:
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps({"ok": True, "conversation": conv},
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
                page.wait_for_selector("#historyList .recent-item.history-item")
                page.evaluate("""() => {
                  document.getElementById("historyList")
                    .querySelector(".recent-item.history-item")?.click(); }""")
                page.wait_for_function(
                    "() => document.body.innerText.includes('기존 대화 첫 답')",
                    timeout=20000)

                # Claw 화면으로 옮긴 뒤 "새 채팅"을 누른다.
                page.locator("#clawNavButton").click()
                page.wait_for_function(
                    "() => document.querySelector('.app-shell')?.dataset.state === 'claw'",
                    timeout=20000)
                page.locator("#newChatButton").click()
                page.wait_for_function(
                    "() => document.querySelector('.app-shell')?.dataset.state === 'chat'",
                    timeout=20000)
                # 화면은 Chat으로 옮겨오되 대화는 새로 시작해야 한다.
                active_id = page.evaluate(
                    "() => window.PadiemChatConversationState?.getConversationId()")
                assert not active_id, \
                    f"새 채팅 뒤 대화 id가 비어 있어야 한다: {active_id!r}"

                page.locator("#messageInput").fill(NEW_Q)
                page.locator("#sendButton").click()
                page.wait_for_function(
                    "() => document.body.innerText.includes('새 답')", timeout=20000)

                assert captured, "질문 요청이 있어야 한다"
                payload = captured[-1]
                assert not payload.get("conversation_id"), \
                    f"요청에 대화 id가 없어야 한다: {payload.get('conversation_id')!r}"
                assert [(m.get("role"), m.get("content"))
                        for m in payload.get("messages") or []] == [("user", NEW_Q)], \
                    "요청에 기존 대화 메시지가 실리면 안 된다"
                old = conversations[-1]
                assert [m["content"] for m in old["messages"]] == [OLD_Q, OLD_A], \
                    "기존 대화는 변하지 않아야 한다"
                assert conversations[0]["title"] == NEW_Q, "새 대화가 만들어져야 한다"

                # 새로고침 뒤 최근 목록 맨 위에 새 대화가 보인다.
                page.reload()
                page.wait_for_selector("#messageInput")
                page.wait_for_selector("#historyList .recent-item.history-item")
                page.wait_for_function(
                    "() => document.querySelector('#historyList .recent-item.history-item')"
                    "?.innerText.includes('새 채팅 뒤 첫 질문')",
                    timeout=20000)
                browser.close()
        finally:
            httpd.shutdown()


if __name__ == "__main__":
    unittest.main()
