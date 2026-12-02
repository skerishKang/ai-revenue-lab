"""#4139 — the executor factory must run the official client for real.

One focused check goes through ``make_oracle_mesh_executor`` so the actual
factory-built read port is exercised: the operator credential reaches the child
on stdin, the argv carries only the public marker, and the invocation is
UTF-8 text. No MeshCentral server and no live credential are involved.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kagent.contracts import ContractError
from kagent.local_agent_mesh_range_read import CommandRangeReadPort
from kagent.local_agent_meshcentral_command_port import ENVELOPE_PREFIX, EXIT_SENTINEL
from kagent.local_agent_meshcentral_private_reader import (
    MeshCentralCliFileReadPort, MeshCentralDownloadFailed,
    MeshCentralReadRefused, _PASSWORD_MARKER,
)
from kagent.local_agent_oracle_mesh_executor import (
    BUSY_PATH, CANCEL_PATH, CHANNEL_HEADER, CHANNEL_SOCKET_TIMEOUT_SECONDS,
    CHANNEL_STALL_SECONDS, DEFAULT_STEP_TIMEOUT_SECONDS, LEASE_RENEW_PATH,
    POLL_PATH, PRODUCT_USER_AGENT, RESULT_PATH,
    OracleMeshChannelRefused, OracleMeshDispatch, OracleMeshExecutor,
    MAX_RESULT_REJECTIONS, OracleMeshExecutionOutcome, _step_timeout_seconds,
    make_oracle_mesh_executor,
)

SECRET = "deployment-channel-secret-value-261017"
PASSWORD = "op3rator-meshtr0ll-secret"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
FILE_PATH = "C:\\ProgramData\\Padiem\\report.txt"


class _StubPort:
    """Stand-in read port; the channel transport is what is under test here.

    The default matches the real port (60), never None: a fake whose default
    was None let the #6327 shape pass — a deadline the real port refuses.
    """

    def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=None):  # noqa: D102
        del node_ref, file_path, timeout_seconds, max_bytes
        return b""


class _RecordingStdin:
    """Records the one credential write even after the real close."""

    def __init__(self):
        self.value = ""
        self.closed = False

    def write(self, text):
        self.value += text

    def close(self):
        self.closed = True


class ChannelTransportHeaderTests(unittest.TestCase):
    """Every channel leg must identify the product, never Python-urllib.

    Cloudflare's Browser Integrity Check refuses the default urllib signature
    with error 1010 *before* the channel secret is evaluated, so the first-party
    product token has to ride on the request while the channel auth header and
    the existing redirect refusal stay exactly as they were.
    """

    class _Response:
        status = 200

        def read(self, _n=-1):  # noqa: D102
            return b'{"ok": true, "dispatch": null}'

        def __enter__(self):  # noqa: D102
            return self

        def __exit__(self, *exc):  # noqa: D102
            return False

    def _executor(self) -> OracleMeshExecutor:
        return OracleMeshExecutor(
            chat_origin="https://chat.padiem.net",
            channel_secret=SECRET,
            read_port=_StubPort(),
        )

    def test_poll_leg_sends_the_product_user_agent_and_keeps_channel_auth(self):
        executor = self._executor()
        sent: dict = {}

        class _Opener:
            def open(self, request, timeout=None):  # noqa: D102
                del timeout
                sent["headers"] = dict(request.header_items())
                return ChannelTransportHeaderTests._Response()

        with patch("urllib.request.build_opener", return_value=_Opener()):
            status, data = executor._https_post(POLL_PATH, None)

        self.assertEqual(status, 200)
        self.assertTrue(data.get("ok"))
        lowered = {name.lower(): value for name, value in sent["headers"].items()}
        self.assertEqual(lowered["user-agent"], PRODUCT_USER_AGENT)
        self.assertNotIn("python-urllib", lowered["user-agent"].lower())
        # Channel auth and content negotiation are untouched by the fix.
        self.assertEqual(lowered[CHANNEL_HEADER.lower()], SECRET)
        self.assertEqual(lowered["content-type"], "application/json")
        self.assertEqual(lowered["accept"], "application/json")


class ChannelSocketDeadlineTests(unittest.TestCase):
    """#4139: the channel gets a socket deadline; a running command keeps none.

    Measured 2026-10-28: one executor met a half-dead TCP path on a single poll and
    blocked for 5 h 36 m with no log line at all (last send and last receive 20,125 s
    apart, 1,971 of 3,099 bytes retransmitted). Nothing was claimable on any PC during
    that time, and the operator saw it as "the PC lane is down". A poll may never own
    the loop, while a command still runs until the console answers by owner decision.
    """

    class _RecordingPort:
        # Contract-audit shape: the fake must accept exactly the real port's
        # keyword interface. The sentinel keeps "the executor left the
        # argument out" observable without letting **call swallow a renamed
        # or mistyped argument the way the old **call fake did.
        _NOT_SENT = object()

        def __init__(self):
            self.calls: list[dict] = []

        def read_bytes(self, *, node_ref, file_path, timeout_seconds=_NOT_SENT, max_bytes=_NOT_SENT):  # noqa: D102
            recorded = {"node_ref": node_ref, "file_path": file_path}
            if timeout_seconds is not self._NOT_SENT:
                recorded["timeout_seconds"] = timeout_seconds
            if max_bytes is not self._NOT_SENT:
                recorded["max_bytes"] = max_bytes
            self.calls.append(recorded)
            return b"ok"

    def _executor(self, **kwargs) -> OracleMeshExecutor:
        return OracleMeshExecutor(
            chat_origin="https://chat.padiem.net",
            channel_secret=SECRET,
            read_port=_StubPort(),
            **kwargs,
        )

    def _opener(self, record: dict, outcome: str = "answer"):
        class _Opener:
            def open(self, request, timeout=None):  # noqa: D102
                record["timeout"] = timeout
                if outcome == "dead":
                    raise OSError("connection reset by peer")
                return ChannelTransportHeaderTests._Response()

        return _Opener()

    def test_every_channel_round_uses_the_socket_deadline(self):
        for path in (POLL_PATH, RESULT_PATH):
            seen: dict = {}
            with patch("urllib.request.build_opener", return_value=self._opener(seen)):
                self._executor()._https_post(path, None)
            self.assertEqual(seen["timeout"], CHANNEL_SOCKET_TIMEOUT_SECONDS, path)

    def test_the_deadline_is_no_ceiling_on_the_work_itself(self):
        port = self._RecordingPort()
        executor = OracleMeshExecutor(
            chat_origin="https://chat.padiem.net", channel_secret=SECRET,
            read_port=port, timeout_seconds=None, channel_timeout_seconds=7,
        )
        executor._execute_read(OracleMeshDispatch(
            dispatch_id="dsp-1", nonce="n" * 32, node_ref=NODE,
            file_path=FILE_PATH, command_id="cmd-1", run_id="run-1",
        ))
        # A None deadline is never handed to the port: the private read port
        # validates the argument and refuses before the official client runs,
        # which is exactly how every read failed from 2026-10-29 to 10-30. An
        # executor without its own deadline defers to the port's default — the
        # sentinel recording fake only carries keys the executor actually sent.
        self.assertNotIn("timeout_seconds", port.calls[0])

        seen: dict = {}
        with patch("urllib.request.build_opener", return_value=self._opener(seen)):
            executor._https_post(POLL_PATH, None)
        self.assertEqual(seen["timeout"], 7)

    def test_a_round_that_never_completes_is_the_only_thing_the_watchdog_stops(self):
        executor = self._executor()
        self.assertFalse(executor.channel_stalled())
        self.assertFalse(executor.watchdog_tick())

        executor._last_round_at = time.monotonic() - CHANNEL_STALL_SECONDS - 1
        self.assertTrue(executor.watchdog_tick())

    def test_a_round_that_answers_badly_is_still_a_round(self):
        executor = self._executor()
        executor._last_round_at = time.monotonic() - CHANNEL_STALL_SECONDS - 1
        seen: dict = {}
        with patch("urllib.request.build_opener",
                   return_value=self._opener(seen, outcome="dead")):
            with self.assertRaises(OracleMeshChannelRefused):
                executor._https_post(POLL_PATH, None)
        self.assertFalse(executor.channel_stalled())

    def test_the_operational_composition_keeps_the_deadline_off_the_dispatch_cap(self):
        executor = make_oracle_mesh_executor(
            chat_origin="https://chat.padiem.net", channel_secret=SECRET,
            meshctrl_js="/opt/padiem/meshcentral/node_modules/meshcentral/meshctrl.js",
            login_user="padiemadmin", password_provider=lambda: PASSWORD,
            channel_timeout_seconds=11,
        )
        self.assertEqual(executor._channel_timeout, 11)
        self.assertIsNone(executor._timeout)

    def test_an_unusable_deadline_refuses_to_start(self):
        for bad in (0, -1, 901, True, "90", None):
            with self.assertRaises(ContractError):
                self._executor(channel_timeout_seconds=bad)


class FactoryRunnerTests(unittest.TestCase):
    def _factory(self) -> OracleMeshExecutor:
        work = Path(self.enterContext(
            __import__("tempfile").TemporaryDirectory(prefix="oracle_exec_4139_")
        ))
        return make_oracle_mesh_executor(
            chat_origin="https://chat.padiem.net",
            channel_secret=SECRET,
            meshctrl_js=str(work / "meshctrl.js"),
            login_user="padiemadmin",
            password_provider=lambda: PASSWORD,
            work_dir=str(work),
        )

    def test_factory_builds_a_read_port_over_the_official_client_command_port(self):
        # 2026-12-02: a file is no longer fetched with the agent's file transfer (a transfer that is cut
        # short keeps the file open inside the agent until it restarts). The composition still uses the real
        # official client, and the read port is built over that very command port, so no stand-in
        # port and no second client is constructible from here.
        executor = self._factory()
        port = executor._read_port
        self.assertIsInstance(port, CommandRangeReadPort)
        self.assertNotIsInstance(port, MeshCentralCliFileReadPort)
        self.assertIs(port._port, executor._command_port)
        self.assertTrue(executor._command_port._meshctrl_js.endswith("meshctrl.js"))

    class _BytesStdin:
        """Records the one credential write (the streaming runner writes bytes) even after the real close."""

        def __init__(self):
            self.value = ""
            self.closed = False

        def write(self, data):
            self.value += data.decode("utf-8") if isinstance(data, bytes) else data

        def flush(self):
            pass

        def close(self):
            self.closed = True

    class _FakePopen:
        """A runcommand child: answers with the transcript it was given and exits."""

        def __init__(self, argv, *, transcript=b"", returncode=0, **kwargs):
            self.argv = list(argv)
            self.kwargs = kwargs
            self.stdin = FactoryRunnerTests._BytesStdin()
            self.stdout = io.BytesIO(transcript)
            self.stderr = io.BytesIO(b"")
            self.returncode = returncode
            self.terminated = False

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.terminated = True

        def wait(self, timeout=None):
            del timeout
            return self.returncode

    @staticmethod
    def _tag_of(argv) -> str:
        """The per-command envelope tag the wrapped script carries; the PC echoes it in its answer."""
        import re as _re

        return _re.search(r"dsp_[0-9a-f]{16,64}:[0-9a-f]{16,64}", " ".join(argv)).group(0)

    @staticmethod
    def _range_transcript(data: bytes, tag: str) -> bytes:
        """What the PC prints for a one-range read of a file holding `data`, as the console returns it."""
        import base64 as _b64
        import hashlib as _hashlib

        reply = ("PADIEM_RANGE=%d:%d:0:%d:raw:%d:%s\r\n%s\r\n" % (
            len(data), 1, len(data), len(data), _hashlib.sha256(data).hexdigest(),
            _b64.b64encode(data).decode("ascii")))
        return (ENVELOPE_PREFIX + tag + ":" + _b64.b64encode(reply.encode("utf-8")).decode("ascii")
                + "\n" + EXIT_SENTINEL + "0\n").encode("utf-8")

    def test_credential_reaches_the_child_on_stdin_and_never_on_argv(self):
        executor = self._factory()
        created: list = []
        content = b"PADIEM MESH\r\nEND\n"

        def fake_popen(argv, **kwargs):
            process = self._FakePopen(
                argv, transcript=self._range_transcript(content, self._tag_of(argv)), **kwargs)
            created.append(process)
            return process

        with patch("subprocess.Popen", side_effect=fake_popen):
            body = executor._read_port.read_bytes(
                node_ref=NODE, file_path=FILE_PATH, timeout_seconds=30,
            )

        self.assertEqual(body, content)
        self.assertEqual(len(created), 1)
        process = created[0]
        # The credential is delivered as UTF-8 text on stdin, once.
        self.assertEqual(process.stdin.value, PASSWORD + "\n")
        self.assertIs(process.kwargs.get("stdin"), subprocess.PIPE)
        # The read is an ordinary command through the official client, never a file transfer.
        argv = process.argv
        self.assertIn("runcommand", argv)
        self.assertNotIn("download", argv)
        self.assertNotIn("--target", argv)
        # The argv carries the public marker, never the credential.
        self.assertIn(_PASSWORD_MARKER, argv)
        self.assertNotIn(PASSWORD, argv)
        self.assertNotIn(PASSWORD + "\n", argv)
        for token in argv:
            self.assertNotIn(PASSWORD, token)

    def test_failed_client_run_still_refuses_without_leaking(self):
        executor = self._factory()
        created: list = []

        def fake_popen(argv, **kwargs):
            process = self._FakePopen(argv, returncode=1, **kwargs)
            created.append(process)
            return process

        with patch("subprocess.Popen", side_effect=fake_popen):
            with self.assertRaises(MeshCentralReadRefused):
                executor._read_port.read_bytes(
                    node_ref=NODE, file_path=FILE_PATH, timeout_seconds=30,
                )
        # A range that was not answered is asked again with fewer bytes, then the read refuses; every
        # child got the credential on stdin only, and none of them started a file transfer.
        self.assertGreaterEqual(len(created), 1)
        for process in created:
            self.assertEqual(process.stdin.value, PASSWORD + "\n")
            self.assertNotIn("download", process.argv)
            self.assertNotIn(PASSWORD, " ".join(process.argv))

    def test_no_input_means_no_forced_pipe(self):
        """A runner call without input must not fabricate an empty stdin write."""
        executor = self._factory()
        captured: dict = {}

        def fake_run(argv, **kwargs):
            captured.update(kwargs)
            return subprocess.CompletedProcess(argv, 0, "", "")

        runner = None
        port = executor._command_port
        # Reach the factory's own runner through the command port's stored runner.
        runner = getattr(port, "_run")
        assert callable(runner)
        with patch("subprocess.run", side_effect=fake_run):
            runner(["node", "--version"], timeout=5)
        self.assertNotIn("input", captured)
        self.assertIs(captured["text"], True)
        self.assertEqual(captured["encoding"], "utf-8")


class EntrypointTests(unittest.TestCase):
    def test_main_refuses_to_start_without_required_configuration(self):
        from kagent.local_agent_oracle_mesh_executor import main

        import io
        import contextlib

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main({"ORACLE_MESH_CHAT_ORIGIN": "https://chat.padiem.net"})
        self.assertEqual(code, 2)
        self.assertIn("refused to start", err.getvalue())
        self.assertNotIn(SECRET, err.getvalue())

    def test_main_refuses_a_non_https_origin_before_reading_anything(self):
        from kagent.local_agent_oracle_mesh_executor import main

        import io
        import contextlib

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main({
                "ORACLE_MESH_CHAT_ORIGIN": "http://chat.padiem.net",
                "ORACLE_MESH_CHANNEL_SECRET_FILE": "/nonexistent/secret",
                "ORACLE_MESH_MESHCTRL_JS": "/nonexistent/meshctrl.js",
                "ORACLE_MESH_LOGIN_USER": "padiemadmin",
                "ORACLE_MESH_PASSWORD_FILE": "/nonexistent/password",
            })
        self.assertEqual(code, 2)


class QueueChannelOriginTests(unittest.TestCase):
    """#5881 follow-on: the claim lane may be served on this host's loopback, nowhere else.

    The 컴2 PC queue listens on 127.0.0.1:8797 and the executor runs on that host, so the
    queue leg can be a same-host call with no TLS in front of it. That relaxation is
    confined to the queue field: the Worker's own origin still has to be https, because
    its traffic can leave the machine, and the secret travels in the same header checked
    the same way by whichever server answers.
    """

    def _queue_origin(self, origin: str) -> OracleMeshExecutor:
        return OracleMeshExecutor(
            chat_origin="https://chat.padiem.net", channel_secret=SECRET,
            read_port=_StubPort(), queue_origin=origin,
        )

    def test_a_loopback_queue_origin_is_accepted_as_written(self):
        for origin in ("http://127.0.0.1:8797", "http://localhost:8797",
                       "http://[::1]:8797"):
            with self.subTest(origin=origin):
                self.assertEqual(self._queue_origin(origin)._queue_origin, origin)

    def test_the_worker_origin_still_refuses_http_even_on_loopback(self):
        for origin in ("http://127.0.0.1:8797", "http://localhost:8797",
                       "http://chat.padiem.net", "ftp://127.0.0.1", "//127.0.0.1:8797"):
            with self.subTest(origin=origin):
                with self.assertRaises(ContractError):
                    OracleMeshExecutor(chat_origin=origin, channel_secret=SECRET,
                                       read_port=_StubPort())

    def test_a_queue_origin_that_could_leave_this_host_is_refused(self):
        for origin in (
            "http://queue.example",
            "http://localhost.evil.example",
            "http://127.0.0.1.attacker.example",
            "http://127.0.0.1:8797@evil.example",
            "http://[::1].evil.example",
            "ftp://127.0.0.1",
            "//127.0.0.1:8797",
            "https://",
        ):
            with self.subTest(origin=origin):
                with self.assertRaises(ContractError):
                    self._queue_origin(origin)

    def test_the_bare_origin_rule_applies_to_the_queue_leg_as_to_the_worker_leg(self):
        for origin in ("http://127.0.0.1:8797/", "https://queue.example/"):
            with self.subTest(origin=origin):
                with self.assertRaises(ContractError):
                    self._queue_origin(origin)


class QueueOriginLaneTests(unittest.TestCase):
    """#5881 follow-on: the claim lane and the answer are asked at two servers.

    The queue answers poll, renew, cancel and busy on this host's loopback. It does not
    serve the result submission — framing the answer and writing the conversation rows
    stay in the Chat Worker — so a configured queue origin must redirect the claim legs
    and leave the submission exactly where it is. Unset, every leg goes to the Worker:
    that is the state the lane ran in before the queue, and the rollback.
    """

    QUEUE = "http://127.0.0.1:8797"
    CHAT = "https://chat.padiem.net"

    def _executor(self, **kwargs) -> OracleMeshExecutor:
        return OracleMeshExecutor(
            chat_origin=self.CHAT, channel_secret=SECRET, read_port=_StubPort(), **kwargs)

    def _urls(self, executor: OracleMeshExecutor, *paths) -> list[str]:
        asked: list[str] = []

        class _Opener:
            def open(self, request, timeout=None):  # noqa: D102
                del timeout
                asked.append(request.full_url)
                return ChannelTransportHeaderTests._Response()

        with patch("urllib.request.build_opener", return_value=_Opener()):
            for path in paths:
                executor._https_post(path, None)
        return asked

    def test_the_claim_legs_go_to_the_queue_and_the_answer_to_the_worker(self):
        urls = self._urls(self._executor(queue_origin=self.QUEUE),
                          POLL_PATH, LEASE_RENEW_PATH, CANCEL_PATH, BUSY_PATH, RESULT_PATH)
        self.assertEqual(urls, [
            self.QUEUE + POLL_PATH, self.QUEUE + LEASE_RENEW_PATH,
            self.QUEUE + CANCEL_PATH, self.QUEUE + BUSY_PATH,
            self.CHAT + RESULT_PATH,
        ])

    def test_without_a_queue_everything_still_goes_to_the_worker(self):
        paths = (POLL_PATH, LEASE_RENEW_PATH, CANCEL_PATH, BUSY_PATH, RESULT_PATH)
        self.assertEqual(self._urls(self._executor(), *paths),
                         [self.CHAT + path for path in paths])

    def test_an_empty_queue_origin_is_the_worker_lane_not_a_broken_one(self):
        for blank in (None, ""):
            with self.subTest(queue_origin=blank):
                executor = self._executor(queue_origin=blank)
                self.assertIsNone(executor._queue_origin)
                self.assertEqual(self._urls(executor, POLL_PATH), [self.CHAT + POLL_PATH])

    def test_the_secret_travels_to_the_queue_exactly_as_it_travels_to_the_worker(self):
        sent: list[dict] = []

        class _Opener:
            def open(self, request, timeout=None):  # noqa: D102
                del timeout
                sent.append(dict(request.header_items()))
                return ChannelTransportHeaderTests._Response()

        executor = self._executor(queue_origin=self.QUEUE)
        with patch("urllib.request.build_opener", return_value=_Opener()):
            executor._https_post(POLL_PATH, None)
            executor._https_post(RESULT_PATH, None)

        for headers in sent:
            lowered = {name.lower(): value for name, value in headers.items()}
            self.assertEqual(lowered[CHANNEL_HEADER.lower()], SECRET)
            self.assertEqual(lowered["user-agent"], PRODUCT_USER_AGENT)


class ResultSubmitTests(unittest.TestCase):
    """0-byte outcomes carry the canonical empty digest; refusals keep the hold."""

    def _executor(self, transport) -> OracleMeshExecutor:
        return OracleMeshExecutor(
            chat_origin="https://chat.padiem.net",
            channel_secret=SECRET,
            read_port=_StubPort(),
            transport=transport,
        )

    def _dispatch(self) -> OracleMeshDispatch:
        return OracleMeshDispatch(
            dispatch_id="dsp-1", nonce="n" * 32, node_ref=NODE,
            file_path=FILE_PATH, command_id="cmd-1", run_id="run-1",
        )

    def test_empty_body_submits_the_canonical_empty_digest(self):
        seen: dict = {}

        def transport(path, payload):
            seen["path"] = path
            seen["payload"] = dict(payload)
            return 200, {"ok": True, "status": "failed"}

        executor = self._executor(transport)
        outcome = OracleMeshExecutionOutcome(termination="exited", exit_code=1, body=b"")
        result = executor.submit(self._dispatch(), outcome)

        self.assertTrue(result.get("ok"))
        self.assertEqual(seen["path"], RESULT_PATH)
        self.assertEqual(seen["payload"]["content_bytes"], 0)
        self.assertEqual(
            seen["payload"]["content_sha256"], hashlib.sha256(b"").hexdigest()
        )

    def test_dispatch_rejection_is_retried_bounded_then_quarantined(self):
        # The same 409 code is also answered while the row is still an
        # unfinished received row, so the held outcome is kept for a few
        # attempts — then preserved with the cause instead of looping
        # forever or vanishing silently.
        attempts = []

        def transport(path, payload):
            attempts.append(path)
            return 409, {"ok": False, "error": {"code": "oracle_mesh_dispatch_rejected"}}

        executor = self._executor(transport)
        outcome = OracleMeshExecutionOutcome(termination="exited", exit_code=1, body=b"")
        first = executor.submit(self._dispatch(), outcome)
        self.assertFalse(first.get("ok"))
        self.assertTrue(first.get("retryable"))
        self.assertTrue(executor.resend_pending)
        final = None
        for _ in range(MAX_RESULT_REJECTIONS + 1):
            if not executor.resend_pending:
                break
            final = executor.resend_pending_result()
        self.assertTrue(final.get("dropped"))
        self.assertTrue(final.get("quarantined"))
        self.assertEqual(final.get("status"), 409)
        self.assertFalse(executor.resend_pending)
        self.assertEqual(len(attempts), MAX_RESULT_REJECTIONS)

    def test_fingerprint_mismatch_is_quarantined_immediately(self):
        # The held bytes differ from what the server pinned first: resending
        # cannot change that, so the result is preserved with the cause on
        # the first refusal instead of looping.
        def transport(path, payload):
            return 409, {
                "ok": False, "error": {"code": "oracle_mesh_result_fingerprint_mismatch"}
            }

        executor = self._executor(transport)
        outcome = OracleMeshExecutionOutcome(termination="exited", exit_code=0, body=b"abc")
        first = executor.submit(self._dispatch(), outcome)
        self.assertFalse(first.get("ok"))
        self.assertTrue(first.get("dropped"))
        self.assertTrue(first.get("quarantined"))
        self.assertFalse(first.get("retryable"))
        self.assertFalse(executor.resend_pending)


class ClaimGateTests(unittest.TestCase):
    """#5462: a host that is not the active target must not claim.

    The failover controller hands out an epoch and this host's decision
    file says which target owns the claim. When it is not this host, the
    executor must not even ask the channel for a dispatch, so the same
    work can never be claimed by both hosts at once.
    """

    def _executor(self, gate, transport=None) -> OracleMeshExecutor:
        return OracleMeshExecutor(
            chat_origin="https://chat.padiem.net",
            channel_secret=SECRET,
            read_port=_StubPort(),
            transport=transport,
            claim_gate=gate,
        )

    def test_a_closed_gate_means_the_channel_is_never_polled(self):
        polled = []

        def transport(*_args, **_kwargs):
            polled.append(True)
            raise AssertionError("the channel must not be polled")

        executor = self._executor(lambda: False, transport)
        self.assertIsNone(executor.run_once())
        self.assertEqual(polled, [])

    def test_an_open_gate_polls_as_before(self):
        polled = []

        def transport(*_args, **_kwargs):
            polled.append(True)
            return 200, {"ok": True, "dispatch": None}

        executor = self._executor(lambda: True, transport)
        self.assertIsNone(executor.run_once())
        self.assertEqual(len(polled), 1)

    def test_a_non_callable_gate_is_refused(self):
        with self.assertRaises(ContractError):
            OracleMeshExecutor(
                chat_origin="https://chat.padiem.net",
                channel_secret=SECRET,
                read_port=_StubPort(),
                claim_gate="yes",
            )

    def test_a_host_without_a_gate_keeps_the_historical_behaviour(self):
        polled = []

        def transport(*_args, **_kwargs):
            polled.append(True)
            return 200, {"ok": True, "dispatch": None}

        executor = OracleMeshExecutor(
            chat_origin="https://chat.padiem.net",
            channel_secret=SECRET,
            read_port=_StubPort(),
            transport=transport,
        )
        self.assertIsNone(executor.run_once())
        self.assertEqual(len(polled), 1)


class PollPresenceTests(unittest.TestCase):
    """#5553: presence rides on the existing poll, and never blocks it."""

    def _executor(self, presence_provider=None, transport=None, gate=None):
        return OracleMeshExecutor(
            chat_origin="https://chat.padiem.net",
            channel_secret=SECRET,
            read_port=_StubPort(),
            transport=transport,
            claim_gate=gate,
            presence_provider=presence_provider,
        )

    def test_the_poll_carries_the_presence_beat(self):
        seen: dict = {}

        def transport(path, payload):
            seen["path"] = path
            seen["payload"] = payload
            return 200, {"ok": True, "dispatch": None}

        executor = self._executor(
            lambda: [{"device_id": NODE, "connected": True}], transport
        )
        self.assertIsNone(executor.run_once())
        self.assertEqual(seen["path"], POLL_PATH)
        self.assertEqual(
            seen["payload"], {"presence": [{"device_id": NODE, "connected": True}]}
        )

    def test_a_failed_presence_probe_omits_the_field_and_polls(self):
        probed = []

        def broken_provider():
            probed.append(True)
            raise RuntimeError("listdevices refused")

        seen: dict = {}

        def transport(path, payload):
            seen["path"] = path
            seen["payload"] = payload
            return 200, {"ok": True, "dispatch": None}

        executor = self._executor(broken_provider, transport)
        self.assertIsNone(executor.run_once())
        self.assertEqual(probed, [True])
        # The historical body is untouched: no presence key, poll still runs.
        self.assertEqual(seen["path"], POLL_PATH)
        self.assertIsNone(seen["payload"])

    def test_an_inactive_host_polls_without_presence_at_all(self):
        polled = []
        probed = []

        def transport(*_args, **_kwargs):
            polled.append(True)
            raise AssertionError("an inactive host must not poll")

        def provider():
            probed.append(True)
            return [{"device_id": NODE, "connected": True}]

        executor = self._executor(provider, transport, gate=lambda: False)
        self.assertIsNone(executor.run_once())
        self.assertEqual(polled, [])
        self.assertEqual(probed, [])



class MultiplePresenceEntrypointTests(unittest.TestCase):
    def _beats(self, configured, refused=False):
        import kagent.local_agent_oracle_mesh_executor as entry
        import kagent.local_agent_mesh_failover as failover
        class Stop(Exception): pass
        captured = {}
        def factory(**kwargs):
            captured["provider"] = kwargs["presence_provider"]
            raise Stop()
        class Presence:
            def __init__(self, **kwargs): pass
            def is_connected(self, device): return device.endswith("1")
        env = {"MESH_FAILOVER_DEVICE_ID": configured, "ORACLE_MESH_PASSWORD_FILE": "fake",
               "ORACLE_MESH_CHANNEL_SECRET_FILE": "fake", "ORACLE_MESH_MESHCTRL_JS": "fake",
               "ORACLE_MESH_LOGIN_USER": "synthetic", "ORACLE_MESH_CHAT_ORIGIN": "https://chat.example.test"}
        with patch.object(entry, "deployment_secret_password_provider", return_value=lambda: "fake"), \
             patch.object(entry, "_read_secret_file", return_value=SECRET), \
             patch.object(entry, "make_oracle_mesh_executor", side_effect=factory), \
             patch.object(failover, "MeshCentralDevicePresence", Presence):
            if refused:
                self.assertEqual(entry.main(env), 2)
                return None
            with self.assertRaises(Stop): entry.main(env)
        seen = []
        executor = OracleMeshExecutor(chat_origin="https://chat.example.test", channel_secret=SECRET,
            read_port=_StubPort(), presence_provider=captured["provider"],
            transport=lambda path, payload: (seen.append(payload) or (200, {"ok": True, "dispatch": None})))
        executor.run_once()
        return seen[0]

    def test_multiple_devices_reach_the_actual_poll_envelope(self):
        self.assertEqual(self._beats("pc@mesh+1, pc@mesh+2"), {"presence": [
            {"device_id": "pc@mesh+1", "connected": True}, {"device_id": "pc@mesh+2", "connected": False}]})

    def test_single_value_and_absent_setting_are_backward_compatible(self):
        self.assertEqual(self._beats("pc@mesh+1"), {"presence": [{"device_id": "pc@mesh+1", "connected": True}]})
        self.assertIsNone(self._beats(""))

    def test_eight_devices_are_carried_and_duplicates_do_not_duplicate_beats(self):
        self.assertEqual(len(self._beats(",".join("pc"+str(i) for i in range(8)))["presence"]), 8)
        self.assertEqual(len(self._beats("pc1,pc1")["presence"]), 1)

    def test_nine_devices_or_empty_segments_are_refused_before_factory(self):
        self.assertIsNone(self._beats(",".join("pc"+str(i) for i in range(9)), refused=True))
        self.assertIsNone(self._beats("pc1,", refused=True))


class ReadDeadlineRegressionTests(unittest.TestCase):
    """2026-10-30: every read failed because None reached the port's validator.

    The executor sent ``timeout_seconds=None``; the private read port refuses a
    non-integer before the official client is started, and ``_execute_read``
    turned that refusal into the same fixed marker a real PC failure produces.
    These pin both halves: the value the real port accepts, and the one-line
    reason a refusal leaves behind.
    """

    def _dispatch(self) -> OracleMeshDispatch:
        return OracleMeshDispatch(
            dispatch_id="dsp-read-1", nonce="n" * 32, node_ref=NODE,
            file_path=FILE_PATH, command_id="cmd-1", run_id="run-1",
        )

    def test_a_read_without_an_executor_deadline_reaches_the_client(self):
        with tempfile.TemporaryDirectory(prefix="padiem_read_deadline_") as work:
            seen: dict = {}

            def runner(argv, *, timeout, input):
                seen["timeout"] = timeout
                target = argv[argv.index("--target") + 1]
                with open(target, "wb") as handle:
                    handle.write(b"[fonts]\r\n")
                return SimpleNamespace(returncode=0)

            port = MeshCentralCliFileReadPort(
                command_runner=runner,
                meshctrl_js=r"C:\meshcentral-test\node_modules\meshcentral\meshctrl.js",
                login_user="padiemadmin",
                password_provider=lambda: PASSWORD,
                url="wss://127.0.0.1:4443",
                work_dir=work,
            )
            executor = OracleMeshExecutor(
                chat_origin="https://chat.padiem.net", channel_secret=SECRET,
                read_port=port, timeout_seconds=None,
            )
            outcome = executor._execute_read(self._dispatch())
        self.assertEqual(outcome.exit_code, 0, outcome.body)
        self.assertEqual(outcome.body, b"[fonts]\r\n")
        # The port's own default applied instead of a refused None.
        self.assertIsInstance(seen["timeout"], int)

    def test_a_named_deadline_is_the_base_the_read_multiplies(self):
        class _Recording:
            def __init__(self):
                self.calls: list[dict] = []

            def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=None):
                self.calls.append({"node_ref": node_ref, "file_path": file_path,
                                   "timeout_seconds": timeout_seconds, "max_bytes": max_bytes})
                return b"ok"

        port = _Recording()
        executor = OracleMeshExecutor(
            chat_origin="https://chat.padiem.net", channel_secret=SECRET,
            read_port=port, timeout_seconds=45,
        )
        executor._execute_read(self._dispatch())
        self.assertEqual(port.calls[0]["timeout_seconds"], 180)

    def test_a_refused_read_names_the_class_and_reason_without_content(self):
        class _Refusing:
            def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=None):
                del node_ref, file_path, timeout_seconds, max_bytes
                raise MeshCentralReadRefused(
                    "the official meshcentral client refused the private read: "
                    "Unable to download file: not connected"
                )

        executor = OracleMeshExecutor(
            chat_origin="https://chat.padiem.net", channel_secret=SECRET,
            read_port=_Refusing(), timeout_seconds=None,
        )
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            outcome = executor._execute_read(self._dispatch())
        self.assertEqual(outcome.exit_code, 1)
        self.assertEqual(outcome.body, b"PADIEM_PC_FILE_ERROR:read_failed")
        line = stderr.getvalue()
        self.assertIn("phase=read_failed", line)
        self.assertIn("MeshCentralReadRefused", line)
        self.assertIn("not connected", line)
        self.assertNotIn(FILE_PATH, line, "the trace names a reason, not the file")
        refusal = [one for one in line.strip().splitlines() if "phase=read_failed" in one]
        self.assertEqual(len(refusal), 1, "one line per refusal")

    def test_an_unstaged_download_is_reported_as_transfer_failure(self):
        class _Unstaged:
            def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=None):
                del node_ref, file_path, timeout_seconds, max_bytes
                raise MeshCentralDownloadFailed(
                    "the official meshcentral client wrote no staged read"
                )

        executor = OracleMeshExecutor(
            chat_origin="https://chat.padiem.net", channel_secret=SECRET,
            read_port=_Unstaged(), timeout_seconds=None,
        )
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            outcome = executor._execute_read(self._dispatch())
        self.assertEqual(outcome.exit_code, 1)
        self.assertEqual(outcome.body, b"PADIEM_PC_FILE_ERROR:download_failed")
        self.assertIn("phase=download_failed", stderr.getvalue())
        self.assertIn("MeshCentralDownloadFailed", stderr.getvalue())

    def test_a_decode_refusal_never_quotes_the_bytes(self):
        class _Binary:
            def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=None):
                del node_ref, file_path, timeout_seconds, max_bytes
                # A UTF-16LE BOM then an unpaired surrogate: not decodable text
                # (#30 decodes valid BOM-led UTF-16), not UTF-8, not an image.
                return b"\xff\xfe\x00\xd8"

        executor = OracleMeshExecutor(
            chat_origin="https://chat.padiem.net", channel_secret=SECRET,
            read_port=_Binary(), timeout_seconds=None,
        )
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            outcome = executor._execute_read(self._dispatch())
        # #7447: bytes that are neither text nor a known image — the binary
        # refusal names itself, and the trace never quotes the file bytes.
        self.assertEqual(
            outcome.body, b"PADIEM_PC_FILE_ERROR:binary_not_supported")
        self.assertIn("binary_not_supported", stderr.getvalue())


class StepTimeoutSettingTests(unittest.TestCase):
    """The deployment's base PC-step deadline, and the pre-2026-10-17 default."""

    def test_absent_setting_keeps_the_old_default(self):
        self.assertEqual(_step_timeout_seconds({}), DEFAULT_STEP_TIMEOUT_SECONDS)
        self.assertEqual(DEFAULT_STEP_TIMEOUT_SECONDS, 30)
        self.assertEqual(_step_timeout_seconds({"ORACLE_MESH_READ_TIMEOUT_SECONDS": "  "}), 30)

    def test_the_deployment_may_name_its_own_without_a_new_ceiling(self):
        self.assertEqual(
            _step_timeout_seconds({"ORACLE_MESH_READ_TIMEOUT_SECONDS": "90"}), 90,
        )
        self.assertEqual(
            _step_timeout_seconds({"ORACLE_MESH_READ_TIMEOUT_SECONDS": "3600"}), 3600,
        )

    def test_a_nonsense_value_is_refused_before_the_executor_starts(self):
        for bad in ("0", "-5", "fast", "3.5"):
            with self.assertRaises(ContractError):
                _step_timeout_seconds({"ORACLE_MESH_READ_TIMEOUT_SECONDS": bad})


class UserModeCancelProjectionTests(unittest.TestCase):
    """#7215: the poll carries the user-mode stop channel onto the dispatch.

    The server projects a per-dispatch cancel token and the public URL to poll it
    at; the executor parses them onto the dispatch so the file-delivery builder can
    embed them in the SYSTEM-launched user-mode client. Both fields travel together
    or not at all, and a malformed one is refused rather than silently dropped.
    """

    def _dispatch_dict(self, **overrides) -> dict:
        base = {
            "dispatch_id": "dsp-7215",
            "nonce": "n" * 32,
            "node_ref": NODE,
            "file_path": "C:\\__command__",
            "command_id": "cmd-1",
            "run_id": "run-1",
            "kind": "command",
            "command_text": "whoami",
            "user_mode": True,
        }
        base.update(overrides)
        return base

    def _poll(self, dispatch_dict):
        executor = OracleMeshExecutor(
            chat_origin="https://chat.padiem.net",
            channel_secret=SECRET,
            read_port=_StubPort(),
            transport=lambda path, payload: (200, {"ok": True, "dispatch": dispatch_dict}),
        )
        return executor.poll_once()

    def test_poll_parses_the_cancel_poll_url_and_token_onto_the_dispatch(self):
        dispatch = self._poll(self._dispatch_dict(
            cancel_poll_url="https://chat.padiem.net/api/claw/connector/mesh-reads/cancel-poll",
            cancel_token="a" * 64,
        ))
        self.assertIsNotNone(dispatch)
        self.assertTrue(dispatch.user_mode)
        self.assertEqual(
            dispatch.cancel_poll_url,
            "https://chat.padiem.net/api/claw/connector/mesh-reads/cancel-poll",
        )
        self.assertEqual(dispatch.cancel_token, "a" * 64)

    def test_poll_without_the_cancel_fields_leaves_them_none(self):
        dispatch = self._poll(self._dispatch_dict())
        self.assertIsNotNone(dispatch)
        self.assertTrue(dispatch.user_mode)
        self.assertIsNone(dispatch.cancel_poll_url)
        self.assertIsNone(dispatch.cancel_token)

    def test_a_malformed_cancel_field_is_refused(self):
        for bad in ({"cancel_token": 123}, {"cancel_poll_url": ""}, {"cancel_token": None, "cancel_poll_url": 5}):
            with self.assertRaises(OracleMeshChannelRefused):
                self._poll(self._dispatch_dict(**bad))


if __name__ == "__main__":
    unittest.main()


class RecursiveSearchSilentCapDetectionTests(unittest.TestCase):
    """#8048: the executor raises the silence cap only for the recursive search
    command, and only when the command port accepts the keyword."""

    def test_a_recursive_search_command_raises_the_cap(self):
        from kagent.local_agent_search_silent_cap import (
            RECURSIVE_SEARCH_SILENT_CAP_SECONDS,
            recursive_search_silent_cap,
        )
        search = "$ErrorActionPreference='SilentlyContinue'\n$timeLimit=180\n"
        self.assertEqual(
            recursive_search_silent_cap(search),
            RECURSIVE_SEARCH_SILENT_CAP_SECONDS)
        self.assertGreater(RECURSIVE_SEARCH_SILENT_CAP_SECONDS, 60.0)

    def test_a_non_search_command_keeps_the_default_cap(self):
        from kagent.local_agent_search_silent_cap import recursive_search_silent_cap
        self.assertIsNone(recursive_search_silent_cap("hostname.exe"))
        self.assertIsNone(recursive_search_silent_cap(None))
        self.assertIsNone(recursive_search_silent_cap(""))

    def test_the_cap_is_only_handed_to_a_port_that_accepts_it(self):
        from kagent.pc_share_deadline import _port_accepts_silent_cap

        class _ModernPort:
            def run_command(self, *, silent_cap_seconds=None, **kwargs):
                return None

        class _LegacyPort:
            def run_command(self, *, node_ref, command):
                return None

        self.assertTrue(_port_accepts_silent_cap(_ModernPort()))
        self.assertFalse(_port_accepts_silent_cap(_LegacyPort()))


class RecursiveSearchOccupationBoundContract(unittest.TestCase):
    """#8048/#8173 회귀: a recursive search is bounded by its own wall-clock, so
    it can never hold the executor's serial worker past that bound. The #8173
    regression was a 600 s TTL that let one search occupy the worker for ten
    minutes; the 180 s search bound caps the serial occupation at 180 s."""

    def test_the_search_time_limit_is_at_most_180_seconds(self):
        from app.claw_pc_search_command import PC_SEARCH_TIME_LIMIT_SECONDS
        self.assertLessEqual(PC_SEARCH_TIME_LIMIT_SECONDS, 180)
        self.assertGreater(PC_SEARCH_TIME_LIMIT_SECONDS, 0)

    def test_the_search_silence_cap_exceeds_the_search_time_limit(self):
        # The silence bound must not cut the search before its own bound: the
        # search returns a partial result at its time limit, and the silence
        # cap only fires if the PC goes quiet for that long.
        from app.claw_pc_search_command import PC_SEARCH_TIME_LIMIT_SECONDS
        from kagent.local_agent_search_silent_cap import (
            RECURSIVE_SEARCH_SILENT_CAP_SECONDS,
        )
        self.assertGreater(
            RECURSIVE_SEARCH_SILENT_CAP_SECONDS, PC_SEARCH_TIME_LIMIT_SECONDS)
