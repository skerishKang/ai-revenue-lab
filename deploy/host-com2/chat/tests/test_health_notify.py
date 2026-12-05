"""#9378 — health verdict state and the operator notice, without a real service."""
import importlib.util
import json
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


health = load("health")
SOURCE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
KEY = "unit-test-placeholder"
CHAT_URL = "http://127.0.0.1:8798/health"
LOVE_URL = "http://127.0.0.1:8790/healthz"
NOTIFY_URL = "http://127.0.0.1:9/api/ops/notify-event"
H = 3600.0


class Target(unittest.TestCase):
    def test_only_the_two_sites_and_loopback_health_paths_are_accepted(self):
        self.assertEqual(health.parse_target("chat=" + CHAT_URL), ("chat", CHAT_URL))
        self.assertEqual(health.parse_target("lovetree=" + LOVE_URL), ("lovetree", LOVE_URL))
        for bad in ("chat=http://example.com/health", "chat=https://127.0.0.1:8798/health",
                    "pc=" + CHAT_URL, "chat=http://127.0.0.1:8798/other",
                    "chat=http://127.0.0.1:8798/health?x=1", CHAT_URL):
            with self.assertRaises(ValueError):
                health.parse_target(bad)

    def test_check_accepts_healthz_and_reads_status_fail_as_failure(self):
        class Handler(BaseHTTPRequestHandler):
            fail = False

            def do_GET(self):
                body = json.dumps({"status": "fail" if self.fail else "ok"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            ok, status = health.check(f"http://127.0.0.1:{server.server_port}/healthz")
            self.assertTrue(ok)
            self.assertEqual(status, 200)
            Handler.fail = True
            ok, _ = health.check(f"http://127.0.0.1:{server.server_port}/healthz")
            self.assertFalse(ok)
        finally:
            server.shutdown()
            server.server_close()


class Switch(unittest.TestCase):
    def test_lovetree_is_off_unless_the_switch_is_set(self):
        self.assertEqual(health.targets_from(["chat=" + CHAT_URL], None, {}),
                         [("chat", CHAT_URL)])
        both = health.targets_from(["chat=" + CHAT_URL], None,
                                   {health.LOVETREE_SWITCH: LOVE_URL})
        self.assertEqual(both, [("chat", CHAT_URL), ("lovetree", LOVE_URL)])

    def test_the_switch_must_be_a_loopback_health_url(self):
        for bad in ("http://example.com/healthz", "https://127.0.0.1:8790/healthz",
                    "http://127.0.0.1:8790/other"):
            with self.assertRaises(ValueError):
                health.targets_from(["chat=" + CHAT_URL], None,
                                    {health.LOVETREE_SWITCH: bad})
        self.assertEqual(
            health.targets_from(["chat=" + CHAT_URL], None,
                                {health.LOVETREE_SWITCH: "   "}),
            [("chat", CHAT_URL)])

    def test_a_duplicate_site_is_refused(self):
        with self.assertRaises(ValueError):
            health.targets_from(["lovetree=" + LOVE_URL], None,
                                {health.LOVETREE_SWITCH: LOVE_URL})


class LegacyRead(unittest.TestCase):
    def test_url_only_is_a_pure_read_with_no_state_and_no_notice(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"status": "ok"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp) / "state.json"
                argv = ["health.py", "--url",
                        f"http://127.0.0.1:{server.server_port}/health",
                        "--state-file", str(state)]
                with mock.patch.object(sys, "argv", argv):
                    code = health.main()
                self.assertEqual(code, 0)
                self.assertFalse(state.exists())
        finally:
            server.shutdown()
            server.server_close()


class Payload(unittest.TestCase):
    def test_the_notice_carries_fixed_fields_only(self):
        for site, kind in (("chat", health.KIND_DOWN), ("lovetree", health.KIND_RECOVERED)):
            event = health.event_for(site, kind, "health_" + "a" * 40)
            self.assertEqual(set(event), {"site", "kind", "audience", "title", "source_id"})
            self.assertEqual(event["audience"], "real")
            self.assertTrue(0 < len(event["title"]) <= 80)
            self.assertTrue(all(ch.isprintable() for ch in event["title"]))
            self.assertIsNotNone(SOURCE_ID.fullmatch(event["source_id"]))
            for value in event.values():
                self.assertNotIn("http", value)
                self.assertNotIn("/", value)
                self.assertNotIn(KEY, value)

    def test_source_id_is_stable_for_one_episode_and_differs_by_kind(self):
        down = health.source_id("chat", health.KIND_DOWN, 100.0)
        self.assertEqual(down, health.source_id("chat", health.KIND_DOWN, 100.0))
        self.assertNotEqual(down, health.source_id("chat", health.KIND_DOWN, 200.0))
        self.assertNotEqual(down, health.source_id("chat", health.KIND_RECOVERED, 100.0))
        self.assertNotEqual(down, health.source_id("lovetree", health.KIND_DOWN, 100.0))


class Decision(unittest.TestCase):
    def _run(self, verdicts, start=0.0, step=300.0):
        state, notices = None, []
        for index, ok in enumerate(verdicts):
            state, notice = health.advance(state, ok, start + index * step, site="chat")
            if notice is not None:
                notices.append((notice["action"], start + index * step,
                                notice["source_id"]))
            health.settle(state, notice, True, start + index * step)
        return state, notices

    def test_three_consecutive_failures_alert_once(self):
        state, notices = self._run([False, False, False, False, False])
        self.assertEqual([action for action, _, _ in notices], ["down"])
        self.assertEqual(state["status"], "down")
        self.assertEqual(state["failures"], 5)

    def test_recovery_after_the_alert_notifies_once(self):
        state, notices = self._run([False, False, False, True, True])
        self.assertEqual([action for action, _, _ in notices], ["down", "recovered"])
        self.assertEqual(state["status"], "up")
        self.assertEqual(state["failures"], 0)

    def test_recovery_before_the_threshold_does_not_notify(self):
        _, notices = self._run([False, False, True, True])
        self.assertEqual(notices, [])

    def test_same_down_state_repeats_at_most_once_per_six_hours(self):
        state = None
        actions = []
        # 3 failures (down), then one failure every hour past six hours.
        for index in range(3):
            state, notice = health.advance(state, False, index * 300.0, site="chat")
            if notice:
                actions.append(notice["action"])
            health.settle(state, notice, True, index * 300.0)
        base = 2 * 300.0
        for minutes in (60, 120, 240, 359, 360, 361, 720):
            moment = base + minutes * 60.0
            state, notice = health.advance(state, False, moment, site="chat")
            if notice:
                actions.append(notice["action"])
            health.settle(state, notice, True, moment)
        self.assertEqual(actions, ["down", "reminder", "reminder"])

    def test_a_failed_send_is_retried_with_the_same_notice(self):
        state, notice = health.advance(None, False, 0.0, site="chat")
        self.assertIsNone(notice)
        state, notice = health.advance(state, False, 300.0, site="chat")
        self.assertIsNone(notice)
        state, notice = health.advance(state, False, 600.0, site="chat")
        self.assertEqual(notice["action"], "down")
        health.settle(state, notice, False, 600.0)
        retried_state, retried = health.advance(state, False, 900.0, site="chat")
        self.assertEqual(retried, notice)
        health.settle(retried_state, retried, True, 900.0)
        _, again = health.advance(retried_state, False, 1200.0, site="chat")
        self.assertIsNone(again)

    def test_a_failed_recovery_notice_is_retried_on_the_next_success(self):
        state, notice = None, None
        for index in range(3):
            state, notice = health.advance(state, False, index * 300.0, site="chat")
            health.settle(state, notice, True, index * 300.0)
        state, notice = health.advance(state, True, 900.0, site="chat")
        self.assertEqual(notice["action"], "recovered")
        health.settle(state, notice, False, 900.0)
        state, retried = health.advance(state, True, 1200.0, site="chat")
        self.assertEqual(retried, notice)
        health.settle(state, retried, True, 1200.0)
        _, again = health.advance(state, True, 1500.0, site="chat")
        self.assertIsNone(again)


class Send(unittest.TestCase):
    def test_post_carries_the_key_and_named_agent_and_never_follows_a_redirect(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            status = 202
            location = None

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                seen.append((dict(self.headers), self.rfile.read(length)))
                self.send_response(self.status)
                if self.location:
                    self.send_header("Location", self.location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/api/ops/notify-event"
        try:
            event = health.event_for("chat", health.KIND_DOWN, "health_" + "b" * 40)
            self.assertTrue(health.post_event(url, KEY, event))
            headers, body = seen[-1]
            self.assertEqual(headers["X-Padiem-Ops-Notify-Key"], KEY)
            self.assertEqual(headers["User-Agent"], health.NOTIFY_USER_AGENT)
            self.assertEqual(json.loads(body), event)

            Handler.status = 302
            Handler.location = url
            before = len(seen)
            self.assertFalse(health.post_event(url, KEY, event))
            self.assertEqual(len(seen), before + 1)

            Handler.status = 500
            Handler.location = None
            self.assertFalse(health.post_event(url, KEY, event))
        finally:
            server.shutdown()
            server.server_close()

    def test_no_key_or_a_non_ops_url_sends_nothing(self):
        event = health.event_for("chat", health.KIND_DOWN, "health_" + "c" * 40)
        self.assertFalse(health.post_event(NOTIFY_URL, "", event))
        self.assertFalse(health.post_event("http://example.com/x", KEY, event))
        self.assertFalse(health.post_event("https://example.com/x", KEY, event))


class Run(unittest.TestCase):
    def _drive(self, sequence, *, state_file, posts, keys=None, start=0.0):
        moment = {"now": start, "index": 0}
        codes = []

        def check(url):
            chat_ok, love_ok = sequence[moment["index"]]
            return (chat_ok if "8798" in url else love_ok), 200

        def post(url, key, event):
            posts.append(event)
            return True

        for index in range(len(sequence)):
            moment["index"] = index
            moment["now"] = start + index * 300.0
            codes.append(health.run(
                [("chat", CHAT_URL), ("lovetree", LOVE_URL)], str(state_file),
                NOTIFY_URL, now=lambda: moment["now"], check_fn=check,
                post_fn=post, environ=dict(keys or {})))
        return codes

    def test_boundaries_use_the_same_state_file_and_keep_the_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            posts = []
            codes = self._drive(
                [(False, True), (False, True), (False, True), (False, True), (True, True)],
                state_file=state_file, posts=posts,
                keys={"PADIEM_OPS_NOTIFY_KEY_CHAT": KEY})
            self.assertEqual(codes, [1, 1, 1, 1, 0])
            self.assertEqual([event["kind"] for event in posts],
                             ["server_health_down", "server_health_recovered"])
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["sites"]["chat"]["status"], "up")
            self.assertEqual(saved["sites"]["lovetree"]["status"], "up")

    def test_without_a_key_the_check_runs_and_the_notice_is_retried_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            posts = []
            self._drive([(False, True), (False, True), (False, True), (False, True)],
                        state_file=state_file, posts=posts)
            self.assertEqual(posts, [])
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["sites"]["chat"]["pending"]["action"], "down")
            out = []
            moment = [1000.0]
            health.run([("chat", CHAT_URL)], str(state_file), NOTIFY_URL,
                       now=lambda: moment[0], check_fn=lambda url: (False, 0),
                       post_fn=lambda url, key, event: out.append(event) or True,
                       environ={"PADIEM_OPS_NOTIFY_KEY_CHAT": KEY})
            self.assertEqual([event["kind"] for event in out], ["server_health_down"])

    def test_a_corrupt_state_file_starts_clean_and_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text("{not json", encoding="utf-8")
            code = health.run([("chat", CHAT_URL)], str(state_file), NOTIFY_URL,
                              now=lambda: 0.0, check_fn=lambda url: (True, 200),
                              post_fn=lambda *args: True,
                              environ={"PADIEM_OPS_NOTIFY_KEY_CHAT": KEY})
            self.assertEqual(code, 0)
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["sites"]["chat"]["status"], "up")


if __name__ == "__main__":
    unittest.main()
