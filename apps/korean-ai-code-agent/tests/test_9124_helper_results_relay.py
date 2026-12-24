"""#9124 step six: the executor carries a finished helper job to the result route.

The queue's finals route is a stand-in here: it answers what a test needs, and the rest of the
executor is the real one, so the relay is pinned on its own: off by default, one job a round,
streams checked again, the outcome built the way a pipe reply is, and ``submit`` doing the rest.
The whole round against the real queue and result route is in
apps/padiem-mesh-queue/tests/test_9124_helper_commands.py.
"""
from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from kagent.local_agent_helper_results import HELPER_FINALS_PATH, completed_helper_job
from kagent.local_agent_oracle_mesh_executor import (
    POLL_PATH, RESULT_PATH, OracleMeshChannelRefused, OracleMeshExecutor,
)
from kagent.local_agent_shell_streams import combine_process_streams

SECRET = "fixture-channel-secret-0123456789"
DISPATCH = "dsp_" + "a" * 32
NONCE = "b" * 64
NODE = "node//helper-direct-alpha"
#: A Korean account's console output, as the helper captured it.
STDOUT = "홍길동 계정의 한글 폴더\r\n".encode("utf-8")


class NoRead:
    def read_bytes(self, *, node_ref, file_path, timeout_seconds=30, max_bytes=None):
        raise AssertionError("the PC is never read on this path")


def _job(stdout=STDOUT, stderr=b"", status="ok", exit_code=0, **changes):
    job = {
        "dispatch_id": DISPATCH, "nonce": NONCE, "node_ref": NODE, "status": status,
        "exit_code": exit_code,
        "stdout_b64": base64.b64encode(stdout).decode("ascii"),
        "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
        "stderr_b64": base64.b64encode(stderr).decode("ascii"),
        "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
    }
    job.update(changes)
    return job


class Channel:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[str, object]] = []

    def __call__(self, path, payload):
        self.calls.append((path, payload))
        if path == RESULT_PATH:
            return 200, {"ok": True}
        if path == POLL_PATH:
            return 200, {"ok": True, "dispatch": None}
        answer = self.answers.pop(0) if self.answers else (200, {"ok": True, "job": None})
        if isinstance(answer, Exception):
            raise answer
        return answer


def _executor(channel, *, helper_results=True, queue_origin="https://queue.invalid"):
    return OracleMeshExecutor(
        chat_origin="https://chat.invalid", channel_secret=SECRET, queue_origin=queue_origin,
        read_port=NoRead(), transport=channel, helper_results=helper_results)


class HelperResultsRelayTests(unittest.TestCase):
    def test_off_by_default_no_request_is_made(self):
        channel = Channel((200, {"ok": True, "job": _job()}))
        executor = OracleMeshExecutor(chat_origin="https://chat.invalid", channel_secret=SECRET,
                                      queue_origin="https://queue.invalid", read_port=NoRead(),
                                      transport=channel)
        self.assertIsNone(completed_helper_job(executor))
        self.assertEqual(channel.calls, [])
        executor.run_once()
        self.assertNotIn(HELPER_FINALS_PATH, [path for path, _ in channel.calls])

    def test_without_a_queue_origin_the_relay_never_asks(self):
        channel = Channel((200, {"ok": True, "job": _job()}))
        self.assertIsNone(completed_helper_job(_executor(channel, queue_origin=None)))
        self.assertEqual(channel.calls, [])

    def test_the_switch_must_be_a_boolean(self):
        with self.assertRaises(Exception):
            _executor(Channel(), helper_results="on")

    def test_a_finished_job_becomes_the_outcome_a_pipe_reply_would_have(self):
        stderr = "경고: 한글 경고 줄\r\n".encode("utf-8")
        channel = Channel((200, {"ok": True, "job": _job(stderr=stderr, exit_code=7)}))
        dispatch, outcome = completed_helper_job(_executor(channel))
        self.assertEqual(channel.calls, [(HELPER_FINALS_PATH, {})])
        self.assertEqual((dispatch.dispatch_id, dispatch.nonce, dispatch.node_ref), (DISPATCH, NONCE, NODE))
        self.assertEqual((dispatch.kind, dispatch.user_mode), ("command", True))
        self.assertEqual((outcome.termination, outcome.exit_code), ("exited", 7))
        self.assertEqual(outcome.body, combine_process_streams(STDOUT, stderr))
        self.assertIsNone(outcome.helper_receipt)

    def test_status_words_map_to_the_result_routes_own_terminations(self):
        for status, exit_code, expected in (
            ("ok", 0, ("exited", 0)),
            ("error", 2, ("exited", 2)),
            ("ok", None, ("no_exit_code", None)),
            ("cancelled", 1, ("cancelled", None)),
        ):
            with self.subTest(status=status, exit_code=exit_code):
                job = _job(status=status, exit_code=exit_code)
                _, outcome = completed_helper_job(_executor(Channel((200, {"ok": True, "job": job}))))
                self.assertEqual((outcome.termination, outcome.exit_code), expected)

    def test_a_job_that_does_not_hold_together_is_left_alone(self):
        for job in (
            _job(stdout_sha256="c" * 64),                       # bytes do not match
            _job(stdout_b64="not base64!"),
            _job(nonce="short"),
            _job(dispatch_id="dsp_not_one"),
            _job(status="maybe"),
            _job(exit_code="0"),
            {**_job(), "extra": 1},
            {key: value for key, value in _job().items() if key != "node_ref"},
        ):
            with self.subTest(job=sorted(job)):
                self.assertIsNone(completed_helper_job(_executor(Channel((200, {"ok": True, "job": job})))))
        for answer in ((200, {"ok": True, "job": None}), (404, {}), (503, {"ok": False}),
                       OracleMeshChannelRefused("down", leg="queue")):
            with self.subTest(answer=repr(answer)[:40]):
                self.assertIsNone(completed_helper_job(_executor(Channel(answer))))

    def test_a_round_submits_the_relayed_job_through_the_ordinary_submit(self):
        channel = Channel((200, {"ok": True, "job": _job()}))
        executor = _executor(channel)
        report = executor.run_once()
        self.assertEqual(report.get("ok"), True)
        self.assertEqual([path for path, _ in channel.calls], [HELPER_FINALS_PATH, RESULT_PATH])
        payload = channel.calls[1][1]
        self.assertEqual((payload["dispatch_id"], payload["nonce"], payload["node_ref"]), (DISPATCH, NONCE, NODE))
        self.assertEqual((payload["termination"], payload["exit_code"]), ("exited", 0))
        self.assertEqual(payload["content_utf8"], STDOUT.decode("utf-8"))
        self.assertEqual(payload["content_sha256"], hashlib.sha256(STDOUT).hexdigest())
        # Nothing more to carry: the round goes on to the ordinary poll.
        executor.run_once()
        self.assertEqual([path for path, _ in channel.calls][2:], [HELPER_FINALS_PATH, POLL_PATH])

    def test_a_whole_file_the_helper_read_is_shaped_like_one_the_executor_fetched(self):
        def read(stdout=b"", stderr=b"", **more):
            channel = Channel((200, {"ok": True, "job": _job(stdout, stderr, kind="read", **more)}))
            return completed_helper_job(_executor(channel))
        dispatch, outcome = read("글".encode("utf-16"))
        self.assertEqual((dispatch.kind, outcome.exit_code, outcome.body), ("read", 0, "글".encode("utf-8")))
        for word, said in (("access_denied", "access_denied"), ("changed_during_read", "changed_during_read"),
                           ("too_large", "too_large"), ("not_found", "not_found"), ("something else", "read_failed")):
            _, outcome = read(stderr=word.encode("ascii"), status="error", exit_code=1)
            self.assertEqual((outcome.termination, outcome.exit_code, outcome.body),
                             ("exited", 1, b"PADIEM_PC_FILE_ERROR:" + said.encode("ascii")))
        self.assertEqual(read(status="cancelled", exit_code=None)[1].termination, "cancelled")
        self.assertEqual(read(b"PK\x03\x04\x00\xff")[1].body, b"PADIEM_PC_FILE_ERROR:binary_not_supported")
        self.assertIsNone(completed_helper_job(_executor(Channel((200, {"ok": True, "job": _job(kind="command")})))))

    def test_a_document_the_helper_fetched_goes_as_its_own_bytes_in_one_frame(self):
        source = b"%PDF-1.4 \x00\xff"
        channel = Channel((200, {"ok": True, "job": _job(source, kind="document")}))
        self.assertEqual(_executor(channel).run_once().get("ok"), True)
        path, frame = channel.calls[-1]
        size = int.from_bytes(frame[:4], "big")
        header, body = json.loads(frame[4:4 + size]), frame[4 + size:]
        self.assertEqual((path, body), (RESULT_PATH, source))
        self.assertEqual((header["content_utf8"], header["termination"], header["exit_code"]), ("", "exited", 0))
        self.assertEqual(header["content_blob_media_type"], "application/x-padiem-document-source")
        self.assertEqual(header["content_sha256"], hashlib.sha256(source).hexdigest())
        for stderr, said in ((b"not_found", "not_a_file"), (b"too_large", "source_limit_exceeded"),
                             (b"changed_during_read", "source_changed"), (b"odd", "read_failed"), (b"", "invalid_document")):
            job = _job(b"", stderr, kind="document", **({"status": "error", "exit_code": 1} if stderr else {}))
            dispatch, outcome = completed_helper_job(_executor(Channel((200, {"ok": True, "job": job}))))
            self.assertEqual((dispatch.kind, outcome.exit_code, json.loads(outcome.body)),
                             ("command", 0, {"ok": False, "error": said}))

    def test_a_members_document_never_reaches_this_disk_however_the_server_answers(self):
        source = b"%PDF the member's own file"
        answers = {"not reachable": OracleMeshChannelRefused("down", leg="chat"), "busy": (503, {"ok": False}),
                   "too large": (413, {}), "refused": (400, {"ok": False, "error": {"code": "x"}}),
                   "taken": (200, {"ok": True})}
        for name, answer in answers.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                def transport(path, _payload, answer=answer):
                    if path == HELPER_FINALS_PATH:
                        return 200, {"ok": True, "job": _job(source, kind="document")}
                    if isinstance(answer, Exception):
                        raise answer
                    return answer

                executor = _executor(transport)
                executor._pending_dir = folder
                dispatch, outcome = completed_helper_job(executor)
                executor.submit(dispatch, outcome)
                kept = {path.name: path.read_bytes() for path in Path(folder).iterdir()}
                self.assertFalse([body for body in kept.values() if b"own file" in body], name)
                # A refusal is still written down, only without the file; a restart holds nothing to send.
                self.assertEqual(bool(kept), name == "refused")
                again = _executor(transport)
                again._pending_dir = folder
                self.assertFalse(again.load_pending())

    def test_a_standby_host_carries_nothing(self):
        channel = Channel((200, {"ok": True, "job": _job()}))
        executor = OracleMeshExecutor(
            chat_origin="https://chat.invalid", channel_secret=SECRET,
            queue_origin="https://queue.invalid", read_port=NoRead(), transport=channel,
            helper_results=True, claim_gate=lambda: False)
        self.assertIsNone(executor.run_once())
        self.assertEqual(channel.calls, [])


if __name__ == "__main__":
    unittest.main()
