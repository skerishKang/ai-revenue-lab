"""PC result wait headers through the production local Chat binding and real HTTP.

The binding must forward the two named wait headers back to the Engine and must
not leak every other response header. The file handlers must then turn result
waiting on with a new Chat, fall back to the old polling with an old Chat, and
must not be cut off when Chat waits longer than the binding's read timeout.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import claw_pc_query_step_driver as driver
from app import local_runtime as rt
from app import pc_file_handler, pc_file_transport
from app.claw_pc_query_step_driver import PC_LIST_FILES_TOOL_ID, _make_pc_file_handler

RUN_ID = "run_261226_header"
SUBJECT = "sub_" + "7" * 32
PRODUCT = "padiem-chat"
DEVICE = "pc-com2"
DISPATCH_ID = "dsp_" + "d" * 32
EDGE_SECRET = "edge-secret-" + "z" * 40
SIGN_SECRET = "s" * 40
LIST_OUTPUT = (
    "[{\"Name\":\"notes\",\"Length\":null,"
    "\"LastWriteTimeUtc\":\"2026-12-26T00:00:00Z\",\"PSIsContainer\":true}]"
)


@pytest.fixture(autouse=True)
def _owner_run():
    token = driver._PC_QUERY_OWNER.set((SUBJECT, RUN_ID, PRODUCT, DEVICE))
    try:
        yield
    finally:
        driver._PC_QUERY_OWNER.reset(token)


def _dispatch_row():
    return {"run_id": RUN_ID, "kind": "command", "dispatch_id": DISPATCH_ID}


def _status_row(state):
    return {
        "dispatch_id": DISPATCH_ID, "run_id": RUN_ID, "kind": "command",
        "state": state, "termination": "no_exit_code", "exit_code": None,
    }


def _result_row():
    return {
        "dispatch_id": DISPATCH_ID, "run_id": RUN_ID, "kind": "command",
        "output": LIST_OUTPUT, "result_sha256": "b" * 64,
        "content_sha256": "b" * 64, "content_bytes": len(LIST_OUTPUT.encode()),
        "termination": "no_exit_code", "exit_code": None,
    }


class _ChatServer:
    """One real loopback HTTP server shaped like Chat's engine-files route."""

    def __init__(self):
        self.mode = "new"
        self.extra_headers = {}
        self.requests = []
        self.result_ready = threading.Event()
        self.wait_started = threading.Event()
        self.result_ready_at = None
        self.responded_at = None
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return None

            def do_POST(self):
                length = int(self.headers.get("content-length", "0") or 0)
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                with outer.lock:
                    outer.requests.append({
                        "path": self.path,
                        "headers": dict(self.headers.items()),
                        "body": payload,
                    })
                mode = payload.get("mode")
                waited = False
                if mode == "dispatch":
                    reply = {"ok": True, "dispatch": _dispatch_row()}
                elif mode == "command_status":
                    waited = outer.mode == "new" and "wait" in payload
                    if waited:
                        outer.wait_started.set()
                        outer.result_ready.wait(5.0)
                        outer.responded_at = time.monotonic()
                    reply = {"ok": True, "dispatch": _status_row("done")}
                elif mode == "result":
                    reply = {"ok": True, "dispatch": _result_row()}
                else:
                    reply = {"ok": False, "error": {"code": "not_found"}}
                headers = {}
                if outer.mode == "new":
                    headers["x-padiem-pc-wait-protocol"] = "1"
                    if waited:
                        headers["x-padiem-pc-status-wait"] = "1"
                headers.update(outer.extra_headers)
                data = json.dumps(reply).encode("utf-8")
                self.send_response(200 if reply.get("ok") else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2.0)


def _binding(tmp_path, origin, *, timeout=60.0):
    secret_file = tmp_path / "com2-edge-secret"
    secret_file.write_text(EDGE_SECRET + "\n", encoding="utf-8")
    secret_file.chmod(0o600)
    return rt.LocalChatServiceBinding(
        origin,
        timeout=timeout,
        values={rt.CHAT_EDGE_SECRET_FILE_ENV: str(secret_file)},
    )


def _request(body):
    return rt.LocalRequest(
        "https://padiem-chat.internal/internal/claw/engine-pc-files",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Claw-Engine-Proof": "a" * 64,
        },
        body=json.dumps(body),
    )


def test_binding_keeps_only_the_named_wait_response_headers(tmp_path):
    server = _ChatServer()
    try:
        server.extra_headers = {
            "x-padiem-pc-status-wait": "1",
            "x-other-secret": "drop-me",
            "set-cookie": "session=drop-me",
        }
        binding = _binding(tmp_path, server.origin)
        response = asyncio.run(binding.fetch(_request({"mode": "dispatch"})))
        assert response.status == 200
        assert response.headers == {
            "content-type": "application/json",
            "x-padiem-pc-wait-protocol": "1",
            "x-padiem-pc-status-wait": "1",
        }
        assert server.requests[0]["headers"]["x-claw-engine-proof"] == "a" * 64
        assert server.requests[0]["path"] == "/internal/claw/engine-pc-files"
    finally:
        server.close()


def test_new_chat_wait_turns_on_and_returns_when_the_result_is_ready(
        monkeypatch, tmp_path):
    server = _ChatServer()
    try:
        binding = _binding(tmp_path, server.origin)
        sleeps = []

        async def record_sleep(seconds):
            sleeps.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", record_sleep)
        monkeypatch.setattr(pc_file_transport, "_pc_files_wait_seconds", lambda: 5.0)
        monkeypatch.setattr(pc_file_handler, "_pc_files_wait_seconds", lambda: 5.0)
        handler = _make_pc_file_handler(
            tool_id=PC_LIST_FILES_TOOL_ID, op="list", service=binding,
            request_factory=rt.LocalRequest, secret=SIGN_SECRET,
        )

        def mark_ready():
            server.wait_started.wait(2.0)
            time.sleep(0.15)
            server.result_ready_at = time.monotonic()
            server.result_ready.set()

        timer = threading.Thread(target=mark_ready, daemon=True)
        timer.start()
        started = time.monotonic()
        result = asyncio.run(handler({"path": "."}))
        finished = time.monotonic()
        timer.join(2.0)
        assert result["ok"] is True and result["entry_count"] == 1
        assert sleeps == []
        statuses = [
            request["body"] for request in server.requests
            if request["body"].get("mode") == "command_status"
        ]
        assert len(statuses) == 1
        assert statuses[0]["wait"] > 0 and statuses[0]["seen_state"] == "pending"
        assert server.responded_at is not None and server.result_ready_at is not None
        assert finished - server.result_ready_at < 0.75
        assert finished - started < 2.0
    finally:
        server.close()


def test_old_chat_keeps_the_old_polling_without_wait_headers(
        monkeypatch, tmp_path):
    server = _ChatServer()
    server.mode = "old"
    try:
        binding = _binding(tmp_path, server.origin)
        sleeps = []

        async def record_sleep(seconds):
            sleeps.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", record_sleep)
        monkeypatch.setattr(pc_file_transport, "_pc_files_wait_seconds", lambda: 5.0)
        monkeypatch.setattr(pc_file_handler, "_pc_files_wait_seconds", lambda: 5.0)
        handler = _make_pc_file_handler(
            tool_id=PC_LIST_FILES_TOOL_ID, op="list", service=binding,
            request_factory=rt.LocalRequest, secret=SIGN_SECRET,
        )
        result = asyncio.run(handler({"path": "."}))
        assert result["ok"] is True and result["entry_count"] == 1
        statuses = [
            request["body"] for request in server.requests
            if request["body"].get("mode") == "command_status"
        ]
        assert statuses and all("wait" not in body for body in statuses)
        assert sleeps == [0.5]
    finally:
        server.close()


def test_the_read_timeout_outlives_a_wait_longer_than_the_connection_limit(
        tmp_path):
    server = _ChatServer()
    try:
        binding = _binding(tmp_path, server.origin, timeout=0.15)

        def mark_ready():
            assert server.wait_started.wait(2.0)
            time.sleep(0.35)
            server.result_ready.set()

        timer = threading.Thread(target=mark_ready, daemon=True)
        timer.start()
        started = time.monotonic()
        response = asyncio.run(binding.fetch(_request({
            "mode": "command_status", "dispatch_id": DISPATCH_ID,
            "wait": 1.0, "seen_state": "pending",
        })))
        elapsed = time.monotonic() - started
        timer.join(2.0)
        assert response.status == 200
        assert response.headers.get("x-padiem-pc-wait-protocol") == "1"
        assert response.headers.get("x-padiem-pc-status-wait") == "1"
        assert elapsed >= 0.3
        assert server.requests[0]["body"]["wait"] == 1.0
    finally:
        server.close()
