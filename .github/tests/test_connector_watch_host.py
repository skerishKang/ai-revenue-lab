"""#82 — the host-side watch: systemd facts and the executor's own counters.

Only COM2 can see whether the executor process is alive and whether the #6099
watchdog restarted it; only the executor's journal carries the #6106 line counters.
The judgement is small, so the properties are worth pinning hard: a restart is only a
stall when it was the watchdog's exit code, an unread counter is never zero, and the
line that carries the verdict stays parseable by field.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "connector_watch_host", ROOT / "deploy" / "host-com2" / "connector-watch"
    / "connector_watch_host.py",
)
host = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(host)


class TestCounterParsing(unittest.TestCase):
    def test_the_last_value_wins_and_absent_is_none_not_zero(self) -> None:
        journal = (
            "oracle-mesh-executor result ok=True line_blocked_total=0 line_cleared_total=0\n"
            "noise line_blocked_total_other=9\n"
            "oracle-mesh-executor result ok=True line_blocked_total=3 line_cleared_total=2\n"
        )
        self.assertEqual(host.parse_counters(journal),
                         {"line_blocked_total": 3, "line_cleared_total": 2})
        self.assertEqual(host.parse_counters(""),
                         {"line_blocked_total": None, "line_cleared_total": None})
        self.assertEqual(host.parse_counters("line_blocked_total=abc"),
                         {"line_blocked_total": None, "line_cleared_total": None})

    def test_the_reason_has_no_spaces_so_the_line_stays_one_field(self) -> None:
        verdict = host.counters_verdict({"line_blocked_total": 4, "line_cleared_total": 1})
        self.assertEqual(verdict, ("ok", "line_blocked=4,line_cleared=1"))
        self.assertNotIn(" ", verdict[1])
        self.assertEqual(host.counters_verdict(
            {"line_blocked_total": None, "line_cleared_total": None}),
            ("unknown", "counters_not_seen"))


class TestRefusalsPerLeg(unittest.TestCase):
    """The line is counted per leg, because one text covered two servers once already."""

    def test_each_leg_is_counted_and_an_older_line_is_unattributed(self) -> None:
        window = (
            "oracle-mesh-executor channel refusal: chat channel refused the poll leg=chat\n"
            "oracle-mesh-executor channel refusal: chat channel refused the poll leg=chat\n"
            "oracle-mesh-executor channel refusal: chat channel refused the poll leg=queue\n"
            "oracle-mesh-executor channel refusal: chat channel transport refused\n"
            "unrelated journal noise\n"
        )
        self.assertEqual(host.count_refusals(window),
                         {"chat": 2, "queue": 1, "unattributed": 1})

    def test_an_empty_window_is_zero_and_not_unknown(self) -> None:
        # These are counts of lines in text that was read, so absence is a real answer -
        # unlike line_blocked_total, whose absence means "not seen".
        self.assertEqual(host.count_refusals(""),
                         {"chat": 0, "queue": 0, "unattributed": 0})
        self.assertEqual(host.count_refusals("leg=queue with no refusal line"),
                         {"chat": 0, "queue": 0, "unattributed": 0})

    def test_the_leg_word_is_not_counted_from_another_line(self) -> None:
        window = ("oracle-mesh-executor result ok=True leg=queue\n"
                  "oracle-mesh-executor channel refusal: chat channel refused the poll leg=chat\n")
        self.assertEqual(host.count_refusals(window),
                         {"chat": 1, "queue": 0, "unattributed": 0})

    def test_the_run_prints_one_refusal_line_per_leg(self) -> None:
        from unittest import mock
        journal = ("oracle-mesh-executor channel refusal: chat channel refused the poll leg=queue\n"
                   * 3)
        with mock.patch.object(host, "read_properties", lambda unit: {}), \
                mock.patch.object(host, "read_journal", lambda unit, minutes: journal), \
                mock.patch.object(host, "read_health", lambda url: 200), \
                mock.patch.object(host, "should_notify", lambda state, prev: False), \
                mock.patch.object(host, "_previous", lambda: None), \
                mock.patch.object(host, "_remember", lambda payload: None), \
                mock.patch("sys.stdout", new_callable=lambda: __import__("io").StringIO()) as out:
            host.run(journal_minutes=7)
        line = [row for row in out.getvalue().splitlines()
                if row.startswith("HOST_WATCH_REFUSALS")]
        self.assertEqual(len(line), 1, out.getvalue())
        self.assertEqual(line[0], "HOST_WATCH_REFUSALS chat=0 queue=3 unattributed=0 window_minutes=7")


class TestSystemdJudgement(unittest.TestCase):
    def test_only_failed_or_inactive_is_a_stop(self) -> None:
        for active in ("active", "reloading", "activating", "deactivating"):
            self.assertEqual(host.process_verdict({"active": active})[0], "ok", active)
        for active in ("failed", "inactive"):
            self.assertEqual(host.process_verdict({"active": active}),
                             ("stall", f"executor_{active}"))
        for bad in (None, "unknown", 7):
            self.assertEqual(host.process_verdict({"active": bad})[0], "unknown", bad)

    def test_a_watchdog_restart_is_a_stall_and_a_deploy_restart_is_not(self) -> None:
        previous = {"restarts": 2}
        self.assertEqual(
            host.restart_verdict({"restarts": 3, "exit_status": 87}, previous),
            ("stall", "watchdog_restart_1x"),
        )
        self.assertEqual(
            host.restart_verdict({"restarts": 3, "exit_status": 0}, previous),
            ("ok", "restarted_1x_not_watchdog"),
        )
        self.assertEqual(host.restart_verdict({"restarts": 2, "exit_status": 87}, previous),
                         ("ok", "restarts_2"))

    def test_a_first_observation_sets_the_baseline_without_a_verdict(self) -> None:
        self.assertEqual(host.restart_verdict({"restarts": 5, "exit_status": 87}, None),
                         ("ok", "restarts_5_first_observation"))
        self.assertEqual(host.restart_verdict({"restarts": 5}, {}),
                         ("ok", "restarts_5_first_observation"))

    def test_an_unreadable_restart_count_is_unknown(self) -> None:
        self.assertEqual(host.restart_verdict({"restarts": None}, {"restarts": 1}),
                         ("unknown", "restarts_unreadable"))


class TestHealthAndCombine(unittest.TestCase):
    def test_health_request_sends_named_user_agent(self) -> None:
        from unittest import mock

        response = mock.MagicMock()
        response.__enter__.return_value.status = 200
        with mock.patch.object(host.urllib.request, "urlopen", return_value=response) as urlopen:
            self.assertEqual(host.read_health("https://chat.padiem.net/health"), 200)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "padiem-boot-recovery/1.0")
        self.assertEqual(request.get_header("Accept"), "application/json")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], host.REQUEST_TIMEOUT_SECONDS)


    def test_health_reads_only_200_or_5xx_as_decided(self) -> None:
        self.assertEqual(host.health_verdict(200), ("ok", "chat_health_200"))
        self.assertEqual(host.health_verdict(503), ("stall", "chat_health_503"))
        self.assertEqual(host.health_verdict(None), ("unknown", "chat_health_none"))
        self.assertEqual(host.health_verdict(404), ("unknown", "chat_health_404"))

    def test_stall_outranks_unknown_and_an_unknown_word_cannot_become_ok(self) -> None:
        state, reasons = host.combine({
            "counters": ("unknown", "counters_not_seen"),
            "process": ("stall", "executor_failed"),
        })
        self.assertEqual(state, "stall")
        self.assertEqual(len(reasons), 2)
        self.assertEqual(host.combine({"x": ("weird", "?"), "y": ("ok", "k")})[0], "unknown")

    def test_only_a_changed_state_is_worth_a_message(self) -> None:
        self.assertTrue(host.should_notify("stall", None))
        self.assertTrue(host.should_notify("stall", {"state": "ok"}))
        self.assertFalse(host.should_notify("stall", {"state": "stall"}))
        self.assertTrue(host.should_notify("unknown", {"state": "stall"}))


class TestSystemdParse(unittest.TestCase):
    def test_properties_are_read_as_fields(self) -> None:
        parsed = host.parse_systemd({"ActiveState": "active", "NRestarts": 4,
                                     "ExecMainStatus": 0})
        self.assertEqual(parsed, {"active": "active", "restarts": 4, "exit_status": 0})
        self.assertEqual(host.parse_systemd({"ActiveState": "active", "NRestarts": "x"}),
                         {"active": "active", "restarts": None, "exit_status": None})


class TestTheQueueSideOnTheHost(unittest.TestCase):
    """After the cutover this host is the only place that can see the queue.

    The verdicts are not re-implemented here: the host imports the same module the
    GitHub-side watch uses, and these tests hold that wiring — including the case
    where the module is missing, which must read as UNKNOWN rather than clean.
    """

    def setUp(self) -> None:
        import sys
        sys.path.insert(0, str(ROOT / ".github" / "scripts"))
        import connector_lane_watch as lane
        self.lane = lane
        self._saved = (host.lane_watch, host.QUEUE_BACKEND)

    def tearDown(self) -> None:
        host.lane_watch, host.QUEUE_BACKEND = self._saved

    def test_a_queue_read_uses_the_shared_verdicts(self) -> None:
        from unittest import mock
        host.lane_watch = self.lane
        lane_body = {"ok": True,
                     "unclaimed": {"count": 1, "oldest_seconds": 30},
                     "claimed": {"count": 0, "oldest_seconds": None},
                     "nodes": [{"node_ref": "n1", "open": 1, "oldest_seconds": 30,
                                "waiting": 1, "waiting_oldest_seconds": 30}]}
        with mock.patch.object(host, "_lane_read",
                               lambda origin, secret, devices: (200, lane_body)),                 mock.patch.object(host, "_queue_health",
                                  lambda origin: {"ok": True, "pending_unclaimed": 1,
                                                  "pending_claimed": 0}):
            checks = host.queue_checks(secret="w" * 32, device_ids="device-1")
        self.assertEqual(checks["queue"], ("ok", "queue_claimed_recently"))
        self.assertEqual(checks["pc"], ("ok", "pc_waiting_recently"))
        self.assertEqual(checks["queue_counts"], ("ok", "queue_counts_agree"))

    def test_a_missing_or_refusing_read_is_unknown_by_name(self) -> None:
        from unittest import mock
        host.lane_watch = self.lane
        with mock.patch.object(host, "_lane_read", lambda *a: (403, None)):
            checks = host.queue_checks(secret="w" * 32, device_ids="device-1")
        self.assertEqual(checks["queue"], ("unknown", "lane_status_http_403"))
        with mock.patch.object(host, "_lane_read", lambda *a: (None, None)):
            checks = host.queue_checks(secret="", device_ids="device-1")
        self.assertEqual(checks["queue"], ("unknown", "read_secret_absent"))

        host.lane_watch = None
        checks = host.queue_checks(secret="w" * 32, device_ids="device-1")
        self.assertEqual(checks["queue"], ("unknown", "lane_verdicts_not_installed"))

    def test_the_queue_checks_run_only_after_the_cutover(self) -> None:
        from unittest import mock
        host.lane_watch = self.lane
        host.QUEUE_BACKEND = "com2"
        seen = {}

        def fake_queue_checks():
            seen["called"] = True
            return {"queue": ("ok", "queue_idle")}

        with mock.patch.object(host, "read_properties", lambda unit: {}),                 mock.patch.object(host, "read_journal", lambda unit, minutes: ""),                 mock.patch.object(host, "read_health", lambda url: 200),                 mock.patch.object(host, "queue_checks", fake_queue_checks),                 mock.patch.object(host, "should_notify", lambda state, prev: False),                 mock.patch.object(host, "_previous", lambda: None),                 mock.patch.object(host, "_remember", lambda payload: None),                 mock.patch("sys.stdout", new_callable=lambda: __import__("io").StringIO()):
            host.run()
        self.assertTrue(seen.get("called"), "com2 asks the queue")


class _ServiceHost:
    """Runs the watch's run() with the host reads replaced; the state file is kept in memory."""

    def __init__(self, *, units=None, urls=None):
        self.units = {host.EXECUTOR_UNIT: "active", **(units or {})}
        self.urls = dict(urls or {})
        # The executor part reads as unknown here (no counter lines), so start from unknown too: it is not told.
        self.saved = {"state": "unknown", "restarts": 0}
        self.notes = []

    def _save(self, payload):
        self.saved = payload

    def _notify(self, text):
        self.notes.append(text)
        return "sent"

    def run(self, services):
        import io
        from unittest import mock

        def props(unit):
            state = self.units.get(unit)
            return {} if state is None else {"ActiveState": state, "NRestarts": 0, "ExecMainStatus": 0}

        with mock.patch.object(host, "read_properties", props), \
                mock.patch.object(host, "read_journal", lambda unit, minutes: ""), \
                mock.patch.object(host, "read_health", lambda url: self.urls.get(url, 200)), \
                mock.patch.object(host, "_previous", lambda: self.saved), \
                mock.patch.object(host, "_remember", self._save), \
                mock.patch.object(host, "_notify", self._notify), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            code = host.run(services=services)
        return code, out.getvalue()


class TestServiceList(unittest.TestCase):
    """CONNECTOR_WATCH_SERVICES: each listed unit is judged on its own and told on its own."""

    URL = "http://127.0.0.1:8080/api/community/shares"

    def test_an_empty_list_parses_to_nothing_and_leaves_the_run_as_it_was(self) -> None:
        self.assertEqual(host.parse_services(""), [])
        self.assertEqual(host.parse_services(" , ,"), [])
        h = _ServiceHost()
        code, text = h.run(services="")
        self.assertEqual(code, 0)
        self.assertNotIn("HOST_WATCH_SERVICE", text)
        self.assertEqual(sorted(h.saved), ["last_unknown_notify_at", "restarts", "state",
                                     "unknown_since", "unknown_streak"])

    def test_a_stopped_unit_is_a_stall_once_and_its_recovery_is_told_once(self) -> None:
        h = _ServiceHost(units={"lovetree-api.service": "active"}, urls={self.URL: 200})
        services = "lovetree-api.service=" + self.URL
        h.run(services=services)
        self.assertEqual(h.notes, [], "ok from the start is nothing to say")
        h.units["lovetree-api.service"] = "failed"
        _, text = h.run(services=services)
        self.assertIn("HOST_WATCH_SERVICE=stall unit=lovetree-api.service", text)
        self.assertEqual(len(h.notes), 1)
        self.assertIn("lovetree-api.service", h.notes[0])
        self.assertEqual(h.saved["services"]["lovetree-api.service"], "stall")
        h.run(services=services)
        self.assertEqual(len(h.notes), 1, "still stopped: no second message")
        h.units["lovetree-api.service"] = "active"
        _, text = h.run(services=services)
        self.assertIn("HOST_WATCH_SERVICE=ok unit=lovetree-api.service reasons=none", text)
        self.assertEqual(len(h.notes), 2, "the recovery is told once")

    def test_an_address_that_does_not_answer_200_is_a_stall(self) -> None:
        for answer in (500, 404, None):
            h = _ServiceHost(units={"lovetree-api.service": "active"}, urls={self.URL: answer})
            _, text = h.run(services="lovetree-api.service=" + self.URL)
            self.assertIn(
                f"HOST_WATCH_SERVICE=stall unit=lovetree-api.service reasons=address=http_{answer if answer is not None else 'none'}",
                text, answer)
        h = _ServiceHost(units={"lovetree-api.service": "active"}, urls={self.URL: 200})
        _, text = h.run(services="lovetree-api.service=" + self.URL)
        self.assertIn("HOST_WATCH_SERVICE=ok unit=lovetree-api.service reasons=none", text)

    def test_a_unit_without_an_address_needs_only_its_state(self) -> None:
        h = _ServiceHost(units={"lovetree-api.service": "active"})
        _, text = h.run(services="lovetree-api.service")
        self.assertIn("HOST_WATCH_SERVICE=ok unit=lovetree-api.service reasons=none", text)

    def test_a_malformed_entry_is_unknown_and_the_others_are_still_watched(self) -> None:
        h = _ServiceHost(units={"lovetree-api.service": "failed"})
        _, text = h.run(services="bad name!.service, lovetree-api.service=ftp://nope/x, lovetree-api.service")
        self.assertIn("HOST_WATCH_SERVICE=unknown unit=entry#1 reasons=entry=unit_name_invalid", text)
        self.assertIn("HOST_WATCH_SERVICE=unknown unit=entry#2 reasons=entry=address_invalid", text)
        self.assertIn("HOST_WATCH_SERVICE=stall unit=lovetree-api.service reasons=unit=unit_failed", text)
        self.assertNotIn("bad name", text, "a bad entry is named by its place, never echoed")
        self.assertNotIn("ftp://", text)

    def test_parse_names_each_bad_entry_by_its_place(self) -> None:
        entries = host.parse_services(
            "lovetree-api.service=http://127.0.0.1:1/x,,x y.service,lovetree-api.service,a.service=gopher://h/")
        self.assertEqual([(entry["key"], entry["error"]) for entry in entries], [
            ("lovetree-api.service", None),
            ("entry#3", "unit_name_invalid"),
            ("entry#4", "unit_duplicate"),
            ("entry#5", "address_invalid"),
        ])
        self.assertEqual(entries[0]["url"], "http://127.0.0.1:1/x")


class TestEmailChannel(unittest.TestCase):
    """The host can also tell the owner by mail, with Chat's Resend request shape."""

    TO = "watch-owner@example.test"
    FROM = "padiem-watch@example.test"
    KEY = "re_test_key"
    TEXT = "커넥터 감시(COM2): stall process=executor_failed"

    def _env(self, **overrides: str) -> dict[str, str]:
        values = {
            "B66_ALERT_EMAIL_TO": self.TO,
            "PADIEM_RESEND_API_KEY": self.KEY,
            "PADIEM_RESEND_EMAIL_FROM": self.FROM,
        }
        values.update(overrides)
        return values

    def _opener(self) -> mock.MagicMock:
        opener = mock.MagicMock()
        opener.open.return_value.__enter__.return_value = mock.MagicMock()
        return opener

    def test_all_three_names_send_one_resend_request(self) -> None:
        opener = self._opener()
        with mock.patch.dict(host.os.environ, self._env(), clear=True), \
                mock.patch.object(host.urllib.request, "build_opener", return_value=opener) as build:
            self.assertIsNone(host._send_email(self.TEXT))
        build.assert_called_once()
        request, = opener.open.call_args.args
        self.assertEqual(request.full_url, "https://api.resend.com/emails")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(opener.open.call_args.kwargs["timeout"], host.REQUEST_TIMEOUT_SECONDS)
        self.assertEqual(request.get_header("Authorization"), "Bearer " + self.KEY)
        self.assertEqual(request.get_header("Accept"), "application/json")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("User-agent"), "padiem-connector-watch/1.0")
        self.assertTrue(request.get_header("User-agent"), "a named user agent is required")
        self.assertEqual(json.loads(request.data), {
            "from": self.FROM, "to": [self.TO],
            "subject": "[B66] 커넥터 감시 알림", "text": self.TEXT,
        })

    def test_a_missing_name_sends_no_mail(self) -> None:
        for missing in ("B66_ALERT_EMAIL_TO", "PADIEM_RESEND_API_KEY",
                        "PADIEM_RESEND_EMAIL_FROM"):
            opener = self._opener()
            with mock.patch.dict(host.os.environ, self._env(**{missing: ""}), clear=True), \
                    mock.patch.object(host.urllib.request, "build_opener",
                                      return_value=opener) as build:
                self.assertIsNotNone(host._send_email(self.TEXT), missing)
            build.assert_not_called()
            opener.open.assert_not_called()

    def test_the_key_bearing_request_does_not_follow_a_redirect(self) -> None:
        opener = self._opener()
        with mock.patch.dict(host.os.environ, self._env(), clear=True), \
                mock.patch.object(host.urllib.request, "build_opener",
                                  return_value=opener) as build:
            host._send_email(self.TEXT)
        handler = build.call_args.args[0]()
        self.assertIsInstance(handler, host.urllib.request.HTTPRedirectHandler)
        self.assertIsNone(handler.redirect_request(
            None, None, 302, "Found", {}, "https://elsewhere.example.test/"))
        self.assertEqual(opener.open.call_count, 1, "one request, no second hop")

    def test_mail_failure_leaves_other_channels_and_exit_code_alone(self) -> None:
        import io

        env = {
            "B66_ALERT_TELEGRAM_BOT_TOKEN": "123456:abcdefghijklmnopqrstuvwxyzABCDEFGHIJ",
            "B66_ALERT_TELEGRAM_CHAT_ID": "-1001234567890",
            "B66_ALERT_DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz",
            **self._env(),
        }
        plain_env = {k: v for k, v in env.items() if k not in (
            "B66_ALERT_EMAIL_TO", "PADIEM_RESEND_API_KEY", "PADIEM_RESEND_EMAIL_FROM")}
        urls: list[str] = []

        def urlopen(request, timeout=None):
            urls.append(request.full_url)
            return mock.MagicMock()

        failing = mock.MagicMock()
        failing.open.side_effect = RuntimeError("resend down")
        unused = self._opener()

        def run(values, opener):
            with mock.patch.dict(host.os.environ, values, clear=True), \
                    mock.patch.object(host.urllib.request, "urlopen", side_effect=urlopen), \
                    mock.patch.object(host.urllib.request, "build_opener",
                                      side_effect=lambda handlers: opener), \
                    mock.patch.object(host, "read_properties",
                                      lambda unit: {"ActiveState": "active", "NRestarts": 0,
                                                    "ExecMainStatus": 0}), \
                    mock.patch.object(host, "read_journal", lambda unit, minutes: ""), \
                    mock.patch.object(host, "read_health", lambda url: 200), \
                    mock.patch.object(host, "_previous", lambda: None), \
                    mock.patch.object(host, "_remember", lambda payload: None), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                code = host.run()
            return code, out.getvalue()

        with_mail, text_mail = run(env, failing)
        without_mail, text_plain = run(plain_env, unused)
        self.assertEqual(failing.open.call_count, 1, "the mail was attempted")
        unused.open.assert_not_called()
        self.assertEqual(urls, [
            "https://api.telegram.org/bot" + env["B66_ALERT_TELEGRAM_BOT_TOKEN"] + "/sendMessage",
            env["B66_ALERT_DISCORD_WEBHOOK_URL"],
        ] * 2, "telegram and discord still go out")
        self.assertEqual(with_mail, without_mail)
        self.assertEqual([row for row in text_mail.splitlines() if row.startswith("HOST_WATCH=")],
                         [row for row in text_plain.splitlines() if row.startswith("HOST_WATCH=")])
        self.assertIn("HOST_WATCH_NOTIFY=telegram,discord", text_mail)
        self.assertNotIn(self.KEY, text_mail)


class TestNotifyRequestShapeAndFailures(unittest.TestCase):
    """Discord is told by a named user agent, and a failed channel says so by name.

    The webhook edge blocks the default "Python-urllib/3.x" agent (the same refusal
    the health probe hit once), and a swallowed send failure left no reason behind.
    """

    DISCORD_HOOK = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz"
    TEXT = "커넥터 감시(COM2): stall process=executor_failed"

    def test_the_discord_request_sends_the_named_user_agent(self) -> None:
        response = mock.MagicMock()
        with mock.patch.dict(host.os.environ,
                            {"B66_ALERT_DISCORD_WEBHOOK_URL": self.DISCORD_HOOK},
                            clear=True), \
                mock.patch.object(host.urllib.request, "urlopen",
                                  return_value=response) as urlopen:
            host._notify(self.TEXT)
        (call,) = urlopen.call_args_list
        request = call.args[0]
        self.assertEqual(request.full_url, self.DISCORD_HOOK)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("User-agent"), "padiem-connector-watch/1.0",
                         "the default Python-urllib agent is refused by the edge")
        self.assertEqual(json.loads(request.data), {"content": self.TEXT})

    def test_a_failed_channel_leaves_one_failure_line_without_values(self) -> None:
        import io
        import urllib.error
        env = {
            "B66_ALERT_TELEGRAM_BOT_TOKEN": "123456:abcdefghijklmnopqrstuvwxyzABCDEFGHIJ",
            "B66_ALERT_TELEGRAM_CHAT_ID": "-1001234567890",
            "B66_ALERT_DISCORD_WEBHOOK_URL": self.DISCORD_HOOK,
        }

        def urlopen(request, timeout=None):
            if "discord.com" in request.full_url:
                raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)
            return mock.MagicMock()

        with mock.patch.dict(host.os.environ, env, clear=True), \
                mock.patch.object(host.urllib.request, "urlopen", side_effect=urlopen), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            told = host._notify(self.TEXT)
        self.assertEqual(told, "telegram", "the other channel is untouched")
        lines = [row for row in out.getvalue().splitlines()
                 if row.startswith("HOST_WATCH_NOTIFY_FAILED")]
        self.assertEqual(lines, ["HOST_WATCH_NOTIFY_FAILED=discord:http_403"])
        self.assertNotIn(self.DISCORD_HOOK, out.getvalue())
        self.assertNotIn(env["B66_ALERT_TELEGRAM_BOT_TOKEN"], out.getvalue())

    def test_a_transport_error_names_its_kind_not_the_address(self) -> None:
        import io
        import urllib.error
        env = {"B66_ALERT_DISCORD_WEBHOOK_URL": self.DISCORD_HOOK}

        def urlopen(request, timeout=None):
            raise urllib.error.URLError("connection refused")

        with mock.patch.dict(host.os.environ, env, clear=True), \
                mock.patch.object(host.urllib.request, "urlopen", side_effect=urlopen), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            told = host._notify(self.TEXT)
        self.assertEqual(told, "failed")
        lines = [row for row in out.getvalue().splitlines()
                 if row.startswith("HOST_WATCH_NOTIFY_FAILED")]
        self.assertEqual(lines, ["HOST_WATCH_NOTIFY_FAILED=discord:URLError"])
        self.assertNotIn(self.DISCORD_HOOK, out.getvalue())

    def test_no_failure_line_when_every_configured_channel_succeeds(self) -> None:
        import io
        env = {
            "B66_ALERT_TELEGRAM_BOT_TOKEN": "123456:abcdefghijklmnopqrstuvwxyzABCDEFGHIJ",
            "B66_ALERT_TELEGRAM_CHAT_ID": "-1001234567890",
            "B66_ALERT_DISCORD_WEBHOOK_URL": self.DISCORD_HOOK,
        }
        with mock.patch.dict(host.os.environ, env, clear=True), \
                mock.patch.object(host.urllib.request, "urlopen",
                                  return_value=mock.MagicMock()), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            told = host._notify(self.TEXT)
        self.assertEqual(told, "telegram,discord")
        self.assertNotIn("HOST_WATCH_NOTIFY_FAILED", out.getvalue())

    def test_an_email_failure_names_its_kind(self) -> None:
        import io
        env = {
            "B66_ALERT_EMAIL_TO": "owner@example.test",
            "PADIEM_RESEND_API_KEY": "re_test_key",
            "PADIEM_RESEND_EMAIL_FROM": "watch@example.test",
        }
        failing = mock.MagicMock()
        failing.open.side_effect = RuntimeError("resend down")
        with mock.patch.dict(host.os.environ, env, clear=True), \
                mock.patch.object(host.urllib.request, "build_opener",
                                  return_value=failing), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            told = host._notify(self.TEXT)
        self.assertEqual(told, "failed")
        lines = [row for row in out.getvalue().splitlines()
                 if row.startswith("HOST_WATCH_NOTIFY_FAILED")]
        self.assertEqual(lines, ["HOST_WATCH_NOTIFY_FAILED=email:RuntimeError"])
        self.assertNotIn("re_test_key", out.getvalue())


class _FakeClock:
    def __init__(self):
        self.t = 0
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


class TestChatHealthRecheck(unittest.TestCase):
    def test_first_answer_is_read_once(self) -> None:
        clock = _FakeClock()
        calls = []

        def reader(url):
            calls.append(url)
            return 200

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = host.read_chat_health(
                "http://127.0.0.1:8798/health", reader=reader, sleep=clock.sleep)
        self.assertEqual(result, 200)
        self.assertEqual(len(calls), 1)
        self.assertEqual(clock.sleeps, [])
        self.assertNotIn("recheck_ok", out.getvalue())

    def test_first_none_second_ok_rechecks_and_records(self) -> None:
        clock = _FakeClock()
        answers = iter([None, 200])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = host.read_chat_health(
                "http://127.0.0.1:8798/health",
                reader=lambda url: next(answers), sleep=clock.sleep)
        self.assertEqual(result, 200)
        self.assertEqual(host.health_verdict(result), ("ok", "chat_health_200"))
        self.assertEqual(clock.sleeps, [20])
        self.assertIn("recheck_ok", out.getvalue())

    def test_both_none_keeps_the_existing_judgement(self) -> None:
        clock = _FakeClock()
        answers = iter([None, None])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = host.read_chat_health(
                "http://127.0.0.1:8798/health",
                reader=lambda url: next(answers), sleep=clock.sleep)
        self.assertIsNone(result)
        self.assertEqual(host.health_verdict(result), ("unknown", "chat_health_none"))
        self.assertEqual(clock.sleeps, [20])
        self.assertNotIn("recheck_ok", out.getvalue())


if __name__ == "__main__":
    unittest.main()
