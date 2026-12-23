"""Local stub server for the #261223 boot-request contracts."""
from __future__ import annotations

import json
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

STATIC = Path(__file__).resolve().parents[2] / "static"
CONVERSATION_ID = "chat_" + "a" * 32


def _json_bytes(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class StubHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        pass

    def _send_json(self, payload, code=200):
        raw = _json_bytes(payload)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _record(self, method):
        parsed = urlsplit(self.path)
        with self.server.lock:
            self.server.requests.append({
                "method": method,
                "path": parsed.path,
                "raw_path": self.path,
                "query": parsed.query,
            })
        return parsed

    def _auth_status(self):
        if self.server.auth == "guest":
            return {
                "ok": True, "ready": True, "authenticated": False,
                "member_grade": "free", "history_ready": False,
                "project_files_ready": False, "shared_login_enabled": True,
                "shared_session_present": False, "session_state": "guest",
                "user": None,
            }
        return {
            "ok": True, "ready": True, "authenticated": True,
            "user": {"name": "테스터", "email": "owner-key"},
            "member_grade": "free", "history_ready": True,
            "project_files_ready": True, "shared_login_enabled": True,
            "shared_session_present": True, "session_state": "signed_in",
            "methods": {"password": True},
        }

    def _pairings(self):
        if self.server.auth == "pc":
            return {"ok": True, "codes": [], "selectedDeviceId": None, "links": [{
                "link_id": "link_boot_001", "label": "작업 PC",
                "state": "active", "connection_state": "ready",
                "online": True, "device_kind": "pc",
                "last_seen_at": "2026-12-23T00:00:00Z",
                "created_at": "2026-12-20T00:00:00Z",
            }]}
        return {"ok": True, "links": [], "codes": [], "selectedDeviceId": None}

    def _devices(self):
        devices = []
        if self.server.auth == "pc":
            devices = [{
                "deviceId": "device_boot_001", "deviceName": "작업 PC",
                "platform": "Windows", "state": "CONNECTED", "usable": True,
                "online": True, "executable": True, "selectable": True,
                "connectionState": "ready",
            }]
        return {"ok": True, "available": True, "ownerScoped": True,
                "selectedDeviceId": None, "devices": devices}

    def _api(self, parsed, method):
        path = parsed.path
        auth = self.server.auth
        query = parse_qs(parsed.query)
        if path == "/health":
            return 200, {
                "ok": True, "status": "ok", "runtime": "local",
                "projects": True, "history": True,
                "binary_document_attachment_ready": True,
                "voice_stt_available": True, "auth_configured": True,
                "history_store_bound": True, "projects_code_ready": True,
                "projects_code_store_bound": True,
                "saved_outputs_code_ready": True, "saved_output_store_bound": True,
                "web_tools_ready": True, "deep_research_ready": False,
            }
        if path == "/api/auth/status":
            return 200, self._auth_status()
        if path == "/api/admin/session":
            if auth == "guest":
                return 200, {"ok": True, "authenticated": False, "role": None,
                             "site_feedback_sites": [], "capabilities": {}}
            return 200, {"ok": True, "authenticated": True, "role": None,
                         "site_feedback_sites": [],
                         "capabilities": {"chat_admin": False, "site_feedback_admin": False}}
        if path == "/api/b66/admin/me":
            return 200, {"ok": True, "state": "not_admin", "admin": False}
        if path == "/api/account/model-selection":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "selection": {"tier": "free"}, "restorable_tier": "free"}
        if path == "/api/chat/custom/credential":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "providers": [], "credentials": []}
        if path == "/api/b66/runtime-config":
            return 200, {"ok": True, "runtime": {}}
        if path == "/api/claw/verified-model-choices":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            tier = query.get("tier", ["free"])[0]
            return 200, {"ok": True, "scope": "b14_tier_ready",
                         "complete_inventory": True, "automatic_default": True,
                         "tier": tier, "available": True}
        if path == "/api/chat/conversation-options":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            tier = query.get("tier", ["free"])[0]
            return 200, {
                "tier": tier,
                "models": [{
                    "ref": None, "basis": "basis-a", "label": None,
                    "depth_default": "normal",
                    "depth_choices": ["off", "normal", "deep"],
                    "input_default": None, "input_max": None,
                }],
                "administrator": False, "show_models": False,
                "grade_label": "Free",
                "selection": {"tier": tier, "model": None, "basis": "basis-a",
                              "depth": None, "input_chars": None},
            }
        if path == "/api/pc/pairings":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, self._pairings()
        if path == "/api/pc/helper-updates":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "devices": []}
        if path == "/api/claw/memory/preferences":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "enabled": False}
        if path == "/api/claw/memory":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            delay = float(getattr(self.server, "memory_delay", 0) or 0)
            if delay and method == "GET" and query.get("view") != ["suggestion"]:
                time.sleep(delay)
            if query.get("view") == ["suggestion"]:
                return 200, {"ok": True, "proposal": None}
            return 200, {"ok": True, "next_cursor": None, "memories": [{
                "memory_id": "mem_boot", "memory_type": "preference",
                "name": "기억 테스트", "note": "테스트 메모", "status": "approved",
                "created_at": "2026-12-23T00:00:00Z", "updated_at": "2026-12-23T00:00:00Z",
            }]}
        if path.startswith("/api/claw/memory/"):
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "memory": None}
        if path in ("/api/voice/identity", "/api/claw/voice/identity"):
            delay = float(getattr(self.server, "identity_delay", 0) or 0)
            if delay:
                time.sleep(delay)
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "identity_key": "identity-boot-test"}
        if path in ("/api/voice/live-token", "/api/claw/voice/live-token"):
            return 500, {"ok": False, "error": {"code": "voice_unavailable"}}
        if path == "/api/claw/local-access/devices":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, self._devices()
        if path == "/api/connectors/status":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {
                "ok": True, "workspace_state_authority": True,
                "connectors": [
                    {"connector_id": "connector:google:drive@1", "workspace_state": "not_connected"},
                    {"connector_id": "connector:google:gmail@1", "workspace_state": "not_connected"},
                    {"connector_id": "connector:google:calendar@1", "workspace_state": "not_connected"},
                ],
            }
        if path == "/api/connectors/github/status":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "state": "off", "linked": False}
        if path == "/api/conversations":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "has_more": False, "conversations": [{
                "id": CONVERSATION_ID, "title": "저장된 대화", "updated_at": "2026-12-23",
            }]}
        if path == f"/api/conversations/{CONVERSATION_ID}":
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "conversation": {
                "id": CONVERSATION_ID, "title": "저장된 대화", "project_id": None,
                "messages": [
                    {"role": "user", "content": "저장된 질문"},
                    {"role": "assistant", "content": "저장된 답변"},
                ],
            }}
        if path.startswith("/api/claw/runs"):
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "runs": [], "has_more": False}
        if path.startswith("/api/projects"):
            if auth == "guest":
                return 401, {"ok": False, "error": {"code": "login_required"}}
            return 200, {"ok": True, "projects": [], "files": [], "items": [], "has_more": False}
        if path.startswith("/api/"):
            return 200, {
                "ok": True, "list": [], "items": [], "conversations": [],
                "projects": [], "providers": [], "credentials": [],
                "memories": [], "runs": [], "files": [], "skills": [],
                "devices": [], "links": [], "codes": [],
            }
        return 404, {"ok": False}

    def _handle_api(self, method, parsed):
        code, payload = self._api(parsed, method)
        self._send_json(payload, code)

    def do_GET(self):
        parsed = self._record("GET")
        if parsed.path == "/health" or parsed.path.startswith("/api/"):
            self._handle_api("GET", parsed)
            return
        super().do_GET()

    def do_POST(self):
        parsed = self._record("POST")
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if parsed.path == "/health" or parsed.path.startswith("/api/"):
            self._handle_api("POST", parsed)
            return
        self._send_json({"ok": False}, 404)

    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_POST


class StubServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, auth="free"):
        super().__init__(("127.0.0.1", 0), StubHandler)
        self.auth = auth
        self.identity_delay = 0
        self.memory_delay = 0
        self.requests = []
        self.lock = threading.Lock()

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.server_address[1]}"

    def reset(self):
        with self.lock:
            self.requests = []

    def requests_snapshot(self):
        with self.lock:
            return list(self.requests)

    def count(self, path):
        return sum(1 for row in self.requests_snapshot() if row["path"] == path)

    def urls(self, path):
        return [row["raw_path"] for row in self.requests_snapshot() if row["path"] == path]
