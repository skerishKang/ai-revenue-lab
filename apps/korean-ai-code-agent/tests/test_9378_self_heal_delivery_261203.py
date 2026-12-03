"""#9378: the PC self-heal report goes out the same way as the executor's stall notice.

The watcher (local_agent_mesh_self_heal.run_loop) is a SYSTEM scheduled task on each managed
PC, not a process of the operations host. Its two reports used to carry their own copy of the
delivery: a default address of the file lane's port (nothing answers there on a PC), no
User-Agent (the edge refuses the default one), and, for the second report, a redirect-following
urlopen that would replay the key. They now use the one delivery of local_agent_mesh_stall_watch.

A PC has no PADIEM_OPS_NOTIFY_KEY_PC: the installer sets only the two self-heal flags. Without
the key nothing is sent, by either report, and nothing raises.

No network beyond two throw-away loopback servers, no sleep, no imports from other test files.
"""
from __future__ import annotations

import http.server
import json
import os
import threading
import unittest
import urllib.request
from unittest import mock

from kagent import local_agent_mesh_stall_watch as stall
from kagent.local_agent_mesh_self_heal import Recovery, report_recovery, report_result
from kagent.local_agent_mesh_stall_watch import NOTIFY_KEY_ENV

RECOVERY = Recovery(action="restarted", detail="Mesh Agent restarted", at=1_700_000_000.0,
                    node="PC7", shells_stopped=())


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Wire(unittest.TestCase):
    """Every request of the shared delivery is recorded; any other transport is a failure."""

    def setUp(self):
        self.calls = []
        self.stray = []

        def shared(request, timeout):
            self.calls.append({
                "url": request.full_url, "agent": request.get_header("User-agent"),
                "key": request.get_header("X-padiem-ops-notify-key"), "timeout": timeout,
                "body": json.loads(request.data.decode("utf-8")),
            })
            return _Response()

        def stray(request, *args, **kwargs):
            self.stray.append(getattr(request, "full_url", request))
            raise AssertionError("a second copy of the delivery was used")

        for patcher in (mock.patch.object(stall, "_open_without_redirect", shared),
                        mock.patch.object(urllib.request, "urlopen", stray)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _env(self, **values):
        patcher = mock.patch.dict(os.environ, values)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("PADIEM_MESH_CHAT_ORIGIN", NOTIFY_KEY_ENV):
            if name not in values:
                os.environ.pop(name, None)


class SelfHealDelivery(_Wire):
    def test_both_reports_go_to_the_public_address_with_a_named_user_agent(self):
        self._env(**{NOTIFY_KEY_ENV: "unit-key"})
        report_result(RECOVERY)
        self.assertEqual([call["url"] for call in self.calls], [
            "https://chat.padiem.net/api/ops/notify-event",
            "https://chat.padiem.net/api/ops/pc/self-heal",
        ])
        for call in self.calls:
            self.assertEqual(call["key"], "unit-key")
            self.assertEqual(call["agent"], stall.NOTIFY_USER_AGENT)
            self.assertEqual(call["timeout"], stall.NOTIFY_TIMEOUT_SECONDS)
        self.assertEqual(self.stray, [])

    def test_the_second_report_keeps_its_body(self):
        self._env(**{NOTIFY_KEY_ENV: "unit-key"})
        report_result(RECOVERY)
        self.assertEqual(self.calls[1]["body"], {
            "node": "PC7", "at": 1_700_000_000.0, "action": "restarted",
            "detail": "Mesh Agent restarted", "result": "ok"})
        self.assertEqual(self.calls[0]["body"]["kind"], "agent_stall")

    def test_the_configured_address_is_used_by_both(self):
        self._env(**{NOTIFY_KEY_ENV: "unit-key", "PADIEM_MESH_CHAT_ORIGIN": "http://127.0.0.1:8798/"})
        report_result(RECOVERY)
        self.assertEqual([call["url"] for call in self.calls], [
            "http://127.0.0.1:8798/api/ops/notify-event",
            "http://127.0.0.1:8798/api/ops/pc/self-heal",
        ])

    def test_without_the_key_a_pc_sends_nothing_and_nothing_raises(self):
        self._env()
        self.assertFalse(report_recovery(RECOVERY))
        report_result(RECOVERY)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.stray, [])

    def test_an_empty_key_sends_nothing(self):
        self._env(**{NOTIFY_KEY_ENV: ""})
        report_result(RECOVERY)
        self.assertEqual(self.calls, [])

    def test_a_failing_transport_does_not_raise(self):
        self._env(**{NOTIFY_KEY_ENV: "unit-key"})

        def broken(request, timeout):
            raise OSError("offline")

        with mock.patch.object(stall, "_open_without_redirect", broken):
            self.assertFalse(report_recovery(RECOVERY))
            report_result(RECOVERY)


class _Capture(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):  # noqa: N802
        type(self).seen.append((self.path, self.headers.get("X-Padiem-Ops-Notify-Key")))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


class _Redirect(http.server.BaseHTTPRequestHandler):
    target = ""

    def do_POST(self):  # noqa: N802
        self.send_response(307)
        self.send_header("Location", type(self).target)
        self.end_headers()

    def log_message(self, *args):
        pass


class NoRedirectReplay(unittest.TestCase):
    """The key rides the request: an address that redirects is not followed with it."""

    def _serve(self, handler):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return "http://127.0.0.1:%d" % server.server_address[1]

    def test_a_redirect_is_not_followed_and_the_key_goes_nowhere_else(self):
        _Capture.seen = []
        elsewhere = self._serve(_Capture)
        _Redirect.target = elsewhere + "/captured"
        moved = self._serve(_Redirect)
        with mock.patch.dict(os.environ, {NOTIFY_KEY_ENV: "unit-key"}):
            sent = stall.post_ops_json("/api/ops/pc/self-heal", {"node": "PC7"}, origin=moved)
        self.assertFalse(sent)
        self.assertEqual(_Capture.seen, [])

    def test_a_plain_answer_is_a_send(self):
        _Capture.seen = []
        origin = self._serve(_Capture)
        with mock.patch.dict(os.environ, {NOTIFY_KEY_ENV: "unit-key"}):
            sent = stall.post_ops_json("/api/ops/pc/self-heal", {"node": "PC7"}, origin=origin)
        self.assertTrue(sent)
        self.assertEqual(_Capture.seen, [("/api/ops/pc/self-heal", "unit-key")])


if __name__ == "__main__":
    unittest.main()
