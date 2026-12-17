"""Real browser check for the saved-output trash notice and undo (#9911).

The shipped sidebar list is hidden (#4462), so this harness injects only the
existing #outputsList mount point into the served index.html to open the
real saved-output dialog. All UI code, CSS and API calls are the real ones.
"""
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

STATIC = Path(__file__).resolve().parents[1] / "static"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


def test_saved_output_delete_shows_name_and_undo_restores():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    active = {
        "out1": {
            "id": "out1",
            "title": "저장 답변 제목",
            "content": "저장한 답변 본문",
            "conversation_id": None,
            "project_id": None,
            "created_at": "2026-12-01T00:00:00Z",
            "updated_at": "2026-12-01T00:00:00Z",
        }
    }
    trash = {}
    mutations = []

    def route(r):
        req = r.request
        u = urlsplit(req.url)
        if not req.url.startswith(origin + "/"):
            return r.abort()
        path = u.path
        if path in ("/", "/index.html"):
            response = r.fetch()
            html = response.text()
            marker = '<script src="./outputs.js"></script>'
            assert marker in html
            html = html.replace(marker, '<div id="outputsList"></div>\n  ' + marker, 1)
            return r.fulfill(response=response, body=html)
        if not path.startswith("/api/"):
            return r.continue_()
        method = req.method
        if path == "/api/auth/status":
            body = {
                "ok": True, "ready": True, "authenticated": True,
                "history_ready": True, "project_files_ready": True,
                "saved_outputs_code_ready": True, "saved_output_store_bound": True,
                "shared_login_enabled": True, "shared_session_present": True,
                "user": {"name": "Fixture", "email": "fixture@example.invalid"},
            }
        elif path == "/api/outputs" and method == "GET":
            body = {"outputs": list(active.values()), "next_cursor": None}
        elif path.startswith("/api/outputs/") and method == "GET":
            oid = path.removeprefix("/api/outputs/")
            if oid not in active:
                return r.fulfill(status=404, json={"error": {"code": "saved_output_not_found"}})
            body = {"output": active[oid]}
        elif path.startswith("/api/outputs/") and method == "DELETE":
            oid = path.removeprefix("/api/outputs/")
            mutations.append((method, path))
            if oid not in active:
                return r.fulfill(status=404, json={"error": {"code": "saved_output_not_found"}})
            trash[oid] = dict(active.pop(oid), deleted_at="2026-12-16T00:00:00Z")
            body = {"deleted": True, "id": oid, "trashed": True}
        elif path.startswith("/api/outputs/") and path.endswith("/restore") and method == "POST":
            oid = path.removeprefix("/api/outputs/").removesuffix("/restore")
            mutations.append((method, path))
            if oid not in trash:
                return r.fulfill(status=404, json={"error": {"code": "saved_output_not_found"}})
            active[oid] = {k: v for k, v in trash.pop(oid).items() if k != "deleted_at"}
            body = {"restored": True, "id": oid, "output": active[oid]}
        elif path == "/api/conversations":
            body = {"ok": True, "conversations": [], "has_more": False}
        elif path == "/api/projects":
            body = {"ok": True, "projects": [], "has_more": False}
        else:
            body = {"ok": True}
        r.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                context = browser.new_context(viewport={"width": 390, "height": 844})
                context.route("**/*", route)
                page = context.new_page()
                page.goto(origin + "/", wait_until="networkidle")
                item = page.locator("#outputsList .output-item")
                expect(item).to_have_count(1, timeout=15000)
                item.evaluate("el => el.click()")
                expect(page.locator("#savedOutputDialog")).to_be_visible()
                expect(page.locator("#savedOutputTitleInput")).to_have_value("저장 답변 제목")

                page.locator("#savedOutputDelete").click()
                expect(page.locator("#confirmDialog")).to_be_visible()
                expect(page.locator("#confirmDialogMessage")).to_contain_text("저장 답변 제목")
                page.locator("#confirmDialogConfirm").click()

                expect(page.locator("#outputsList .output-item")).to_have_count(0)
                expect(page.locator("#savedOutputDialog")).to_be_visible()
                status = page.locator("#savedOutputStatus")
                expect(status).to_contain_text("저장 답변 제목")
                undo = status.locator("button")
                expect(undo).to_have_text("되돌리기")
                undo.click()

                expect(page.locator("#savedOutputDialog")).not_to_be_visible()
                expect(page.locator("#outputsList .output-item")).to_have_count(1)
                expect(status).to_have_text("")
                assert active and not trash
                assert mutations == [
                    ("DELETE", "/api/outputs/out1"),
                    ("POST", "/api/outputs/out1/restore"),
                ]
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
