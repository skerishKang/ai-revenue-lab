"""#9124 desktop: the helper's answer to a screen step becomes the outcome the result route knows."""
from __future__ import annotations

import base64
import hashlib
import json
import unittest

from kagent.local_agent_helper_results import completed_helper_job

JPEG = b"\xff\xd8\xff picture"


def _frame(end="acted", note="sent click on 1920x1080; screen effect not verified", picture=b"", **changed):
    body = picture or note.encode("utf-8")
    header = {"v": 1, "state": "x", "reason": None, "screen": None, "result": {
        "termination": end, "exit_code": None, "content_utf8": note,
        "content_sha256": hashlib.sha256(body).hexdigest(), "content_bytes": len(body), **changed}}
    raw = json.dumps(header).encode("utf-8")
    return len(raw).to_bytes(4, "big") + raw + picture


def _outcome(stdout, status="ok", exit_code=0):
    class Executor:
        _helper_results, _queue_origin = True, "https://queue.invalid"

        def _post(self, path, payload):
            return 200, {"ok": True, "job": {
                "dispatch_id": "dsp_" + "a" * 32, "nonce": "b" * 64, "node_ref": "node//x", "kind": "desktop",
                "status": status, "exit_code": exit_code,
                "stdout_b64": base64.b64encode(stdout).decode("ascii"),
                "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
                "stderr_b64": "", "stderr_sha256": hashlib.sha256(b"").hexdigest()}}

    dispatch, outcome = completed_helper_job(Executor())
    assert dispatch.kind == "desktop" and outcome.exit_code is None
    return outcome.termination, outcome.note, outcome.body


class HelperDesktopResult(unittest.TestCase):
    def test_a_picture_and_an_input_come_through_as_they_are(self):
        self.assertEqual(_outcome(_frame("captured", "captured 1x1", JPEG)), ("captured", "captured 1x1", JPEG))
        self.assertEqual(_outcome(_frame())[0], "acted")
        self.assertEqual(_outcome(_frame("not_executed", "screen_locked"), exit_code=1),
                         ("not_executed", "screen_locked", b""))

    def test_a_stop_before_the_step_is_not_done(self):
        self.assertEqual(_outcome(b"", status="cancelled", exit_code=None), ("not_executed", "stopped", b""))

    def test_what_does_not_hold_together_is_unknown_never_undone(self):
        for stdout in (b"", b"\x00\x00", b"plain text", _frame("exited"), _frame(content_sha256="0" * 64),
                       _frame("captured", "captured 1x1"), _frame("acted", "sent", JPEG),
                       _frame("captured", "captured 1x1", b"not a jpeg"), _frame("acted", "한글"),
                       (9).to_bytes(4, "big") + b"[1,2,3,4]"):
            with self.subTest(stdout=stdout[:12]):
                self.assertEqual(_outcome(stdout), ("timed_out", "answer_unreadable", b""))
        self.assertEqual(_outcome(_frame(), status="error", exit_code=None)[0], "timed_out")


if __name__ == "__main__":
    unittest.main()
