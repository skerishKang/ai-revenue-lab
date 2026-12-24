"""Offline QA login -> composer stream tests. No external requests."""
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[1] / "scripts" / "post_deploy_ai_answer_check.py"
spec = importlib.util.spec_from_file_location("ai_answer_check", path)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


CONVERSATION_ID = "chat_" + "a" * 32


def stream_reply(handler, *frames):
    """The composer route's own answer shape: named frames, one after another."""
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.end_headers()
    for name, payload in (("meta", {"stream": True}), *frames):
        handler.wfile.write(f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode())


SAID = ("delta", {"delta": "never print"})


@pytest.mark.parametrize(("mode", "expected"), [
    ("ok", ("PASS", "none")),
    ("503", ("FAIL", "entitlement_unavailable")),
    ("401", ("FAIL", "qa_login_refused")),
    ("401_answer", ("FAIL", "unauthorized")),
    ((SAID,), ("FAIL", "stream_ended_without_done")),
    ((("delta", {"delta": " \n"}), ("done", {"done": True})), ("FAIL", "empty_answer")),
    ((SAID, ("error", {"error": {"code": "stream_error"}})), ("FAIL", "stream_error")),
    ((SAID, ("done", {"done": True, "answer_incomplete": True})), ("FAIL", "answer_cut_short")),
    ((SAID, ("done", {"done": True, "pc_pending": True})), ("FAIL", "turn_still_running")),
])
def test_login_then_one_answer_or_bounded_failure(monkeypatch, capsys, mode, expected):
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass
        def reply(self, status, payload, cookie=False):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if cookie:
                self.send_header("Set-Cookie", "qa_session=fake; Path=/")
            self.end_headers()
            self.wfile.write(body)
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            calls.append(self.path)
            if self.path.endswith("/login"):
                self.reply(401, {"error": {"code": "invalid_credentials"}}, False) if mode == "401" else self.reply(200, {"ok": True}, True)
            elif self.path == "/api/chat/stream":
                assert "qa_session=fake" in self.headers.get("Cookie", "")
                if mode == "401_answer":
                    self.reply(401, {"error": {"code": "unauthorized"}})
                elif mode == "503":
                    self.reply(503, {"error": {"code": "entitlement_unavailable", "message": "never print"}})
                elif mode == "ok":
                    stream_reply(self, SAID, ("done", {"done": True, "conversation_id": CONVERSATION_ID}))
                else:
                    stream_reply(self, *mode)
            else:
                self.reply(404, {})
        def do_DELETE(self):
            calls.append("DELETE " + self.path)
            self.reply(200, {"deleted": True})
        def do_GET(self):
            calls.append(self.path)
            self.reply(200, {"authenticated": True})
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("QA_DEPLOY_USERNAME", "synthetic-user")
    monkeypatch.setenv("QA_DEPLOY_PASSWORD", "synthetic-password")
    try:
        assert check.check(f"http://127.0.0.1:{server.server_port}") == expected
        assert calls.count("/api/chat/stream") == (0 if mode == "401" else 1)
        assert "/api/orchestration" not in calls
        assert calls.count("DELETE /api/conversations/" + CONVERSATION_ID) == (1 if mode == "ok" else 0)
        captured = capsys.readouterr()
        assert "synthetic" not in captured.out + captured.err
        assert "never print" not in captured.out + captured.err
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_missing_credentials_and_bad_origin_fail_closed(monkeypatch):
    monkeypatch.delenv("QA_DEPLOY_USERNAME", raising=False)
    monkeypatch.delenv("QA_DEPLOY_PASSWORD", raising=False)
    assert check.check("http://127.0.0.1:1") == ("FAIL", "qa_credential_missing")
    assert check.check("http://example.com") == ("FAIL", "invalid_chat_origin")
    assert check.check("https://example.com") == ("FAIL", "invalid_chat_origin")


def _canary(code):
    # Kept for readers tracing the real error path: bounded_call raises this
    # class and _check_once converts it to a FAIL tuple before the retry sees it.
    return check.CanaryError(code)


def test_a_transport_blip_is_retried_and_then_passes(monkeypatch):
    """11-09 measured failure: one blip, then the identical request passes."""
    calls = []
    sleeps = []

    def fake_once(base_url):
        calls.append(base_url)
        if len(calls) == 1:
            return ("FAIL", "http_transport_unavailable")
        return ("PASS", "none")

    monkeypatch.setattr(check, "_check_once", fake_once)
    monkeypatch.setattr(check.time, "sleep", sleeps.append)
    assert check.check("https://chat.padiem.net") == ("PASS", "none")
    assert len(calls) == 2
    assert sleeps == [check.TRANSPORT_RETRY_SECONDS]


def test_a_non_transport_code_fails_immediately_without_retry(monkeypatch):
    calls = []
    sleeps = []

    def fake_once(base_url):
        calls.append(base_url)
        return ("FAIL", "empty_answer")

    monkeypatch.setattr(check, "_check_once", fake_once)
    monkeypatch.setattr(check.time, "sleep", sleeps.append)
    assert check.check("https://chat.padiem.net") == ("FAIL", "empty_answer")
    assert len(calls) == 1
    assert sleeps == []


def test_transport_failure_on_every_attempt_still_fails(monkeypatch):
    calls = []
    sleeps = []

    def fake_once(base_url):
        calls.append(base_url)
        return ("FAIL", "http_transport_unavailable")

    monkeypatch.setattr(check, "_check_once", fake_once)
    monkeypatch.setattr(check.time, "sleep", sleeps.append)
    assert check.check("https://chat.padiem.net") == ("FAIL", "http_transport_unavailable")
    assert len(calls) == check.TRANSPORT_ATTEMPTS
    assert sleeps == [check.TRANSPORT_RETRY_SECONDS] * (check.TRANSPORT_ATTEMPTS - 1)


def test_a_real_dropped_connection_is_retried_end_to_end(monkeypatch):
    """The retry engages on the real transport error class, not a mock shape.

    The first turn's POST is answered by closing the socket mid-request
    (the URLError/OSError class bounded_call maps to http_transport_unavailable);
    the second attempt gets a normal answer. On the pre-retry check this test
    fails with ("FAIL", "http_transport_unavailable") — the regression proof.
    """
    state = {"turns": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, status, payload, cookie=False):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if cookie:
                self.send_header("Set-Cookie", "qa_session=fake; Path=/")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.path.endswith("/login"):
                self.reply(200, {"ok": True}, True)
                return
            if self.path == "/api/chat/stream":
                state["turns"] += 1
                if state["turns"] == 1:
                    # Drop the connection without a response: a transport error.
                    self.connection.close()
                    return
                stream_reply(self, SAID, ("done", {"done": True}))
                return
            self.reply(404, {})

        def do_GET(self):
            self.reply(200, {"authenticated": True})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("QA_DEPLOY_USERNAME", "synthetic-user")
    monkeypatch.setenv("QA_DEPLOY_PASSWORD", "synthetic-password")
    monkeypatch.setattr(check.time, "sleep", lambda _s: None)
    try:
        assert check.check(f"http://127.0.0.1:{server.server_port}") == ("PASS", "none")
        assert state["turns"] == 2
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _fake_once(codes):
    """A scripted _check_once: returns the next code on each call."""
    calls = []
    def fake(base_url):
        calls.append(base_url)
        code = codes[min(len(calls) - 1, len(codes) - 1)]
        return ("FAIL", code) if code else ("PASS", "none")
    return fake, calls


def test_a_provider_delay_is_retried_with_a_short_gap(monkeypatch):
    """11-24: one slow provider answer, then the same request passes."""
    sleeps = []
    fake, calls = _fake_once(["upstream_timeout", None])
    monkeypatch.setattr(check, "_check_once", fake)
    monkeypatch.setattr(check.time, "sleep", sleeps.append)
    assert check.check("https://chat.padiem.net") == ("PASS", "none")
    assert len(calls) == 2
    assert sleeps == [check.DELAY_RETRY_SECONDS]


def test_a_persistent_provider_delay_is_degraded_not_fail(monkeypatch):
    """A provider that stays slow for the whole window cannot redden a deploy."""
    sleeps = []
    fake, calls = _fake_once(["upstream_timeout"])
    monkeypatch.setattr(check, "_check_once", fake)
    monkeypatch.setattr(check.time, "sleep", sleeps.append)
    assert check.check("https://chat.padiem.net") == ("DEGRADED", "upstream_timeout")
    assert len(calls) == check.TRANSPORT_ATTEMPTS
    assert sleeps == [check.DELAY_RETRY_SECONDS] * (check.TRANSPORT_ATTEMPTS - 1)


def test_other_provider_delay_codes_share_the_degraded_path(monkeypatch):
    sleeps = []
    fake, calls = _fake_once(["provider_server_error"])
    monkeypatch.setattr(check, "_check_once", fake)
    monkeypatch.setattr(check.time, "sleep", sleeps.append)
    assert check.check("https://chat.padiem.net") == ("DEGRADED", "provider_server_error")
    assert len(calls) == check.TRANSPORT_ATTEMPTS
    assert sleeps == [check.DELAY_RETRY_SECONDS] * (check.TRANSPORT_ATTEMPTS - 1)


@pytest.mark.parametrize("code", [
    "upstream_server_error", "upstream_rate_limited", "upstream_busy",
    "provider_rate_limited",
])
def test_provider_congestion_codes_degrade_like_the_existing_delays(monkeypatch, code):
    """#9585: B14's own 503/429/timeout fact, normalized at the Chat boundary,
    degrades (bounded retries, then DEGRADED) — never FAIL."""
    sleeps = []
    fake, calls = _fake_once([code])
    monkeypatch.setattr(check, "_check_once", fake)
    monkeypatch.setattr(check.time, "sleep", sleeps.append)
    assert check.check("https://chat.padiem.net") == ("DEGRADED", code)
    assert len(calls) == check.TRANSPORT_ATTEMPTS
    assert sleeps == [check.DELAY_RETRY_SECONDS] * (check.TRANSPORT_ATTEMPTS - 1)


@pytest.mark.parametrize("code", [
    "no_safe_error_code", "empty_answer", "entitlement_unavailable",
    "qa_login_refused", "ai_check_unavailable", "unexpected_http_json_shape",
    "upstream_error", "upstream_unavailable", "unauthorized", "invalid_request",
])
def test_other_error_codes_still_fail_on_the_first_attempt(monkeypatch, code):
    """Only the named delay classes get a retry; every other code keeps FAIL."""
    sleeps = []
    fake, calls = _fake_once([code])
    monkeypatch.setattr(check, "_check_once", fake)
    monkeypatch.setattr(check.time, "sleep", sleeps.append)
    assert check.check("https://chat.padiem.net") == ("FAIL", code)
    assert len(calls) == 1
    assert sleeps == []


def test_a_delay_that_turns_into_a_real_defect_fails_immediately(monkeypatch):
    sleeps = []
    fake, calls = _fake_once(["upstream_timeout", "empty_answer"])
    monkeypatch.setattr(check, "_check_once", fake)
    monkeypatch.setattr(check.time, "sleep", sleeps.append)
    assert check.check("https://chat.padiem.net") == ("FAIL", "empty_answer")
    assert len(calls) == 2
    assert sleeps == [check.DELAY_RETRY_SECONDS]


@pytest.mark.parametrize(("verdict", "code", "line", "exit_code"), [
    ("PASS", "none", "ai:PASS", 0),
    ("DEGRADED", "upstream_timeout", "ai:DEGRADED error_code=upstream_timeout", 0),
    ("FAIL", "no_safe_error_code", "ai:FAIL error_code=no_safe_error_code", 1),
])
def test_main_verdict_line_and_exit_code(monkeypatch, capsys, verdict, code, line, exit_code):
    monkeypatch.setattr(check, "check", lambda _base: (verdict, code))
    monkeypatch.setattr(check.argparse.ArgumentParser, "parse_args", lambda self: type(
        "Args", (), {"base_url": "https://chat.padiem.net"})())
    assert check.main() == exit_code
    assert capsys.readouterr().out.strip() == line
