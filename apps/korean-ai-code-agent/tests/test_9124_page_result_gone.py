"""#9124: a page reply the server says can never be taken is dropped, not resent.

A page reply is one short answer to a question that has a time limit. When the server answers that the
page request has ended (410 oracle_mesh_page_gone), no resend can ever succeed, so the executor drops
the held result from memory and from disk instead of sending it again every few seconds. A temporary
refusal (503) of a page reply, and every refusal of any other result, keep their old resend rules.
The transport is injected; no channel or PC is involved.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch, OracleMeshExecutionOutcome, OracleMeshExecutor,
)
from padiem_ai_core.pc_detached_page import PAGE_COMMAND_TEXT

SECRET = "deployment-channel-secret-value-261017"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
JOB = "dsp_" + "e" * 32
class _Port:
    def read_bytes(self, *, node_ref, file_path, timeout_seconds):
        raise AssertionError("a held result is never read again")


FRAME = b"PADIEM_DETACHED_PART:0:4:" + b"YWJjZA=="


def _gone(path, payload):
    return 410, {"ok": False, "error": {"code": "oracle_mesh_page_gone"}}


def _unavailable(path, payload):
    return 503, {"ok": False, "error": {"code": "oracle_mesh_dispatch_unavailable"}}


def _page(**overrides):
    fields = dict(dispatch_id="dsp_" + "9" * 32, nonce="n" * 32, node_ref=NODE, file_path="C:/a.txt",
                  command_id="cmd-9", run_id="run-9", kind="command", command_text=PAGE_COMMAND_TEXT,
                  output_page={"job_id": JOB, "offset": 0, "length": 4})
    fields.update(overrides)
    return OracleMeshDispatch(**fields)


def _outcome():
    return OracleMeshExecutionOutcome(termination="exited", exit_code=0, body=FRAME)


class PageGoneTests(unittest.TestCase):
    def _executor(self, transport, work=None):
        return OracleMeshExecutor(chat_origin="https://chat.padiem.net", channel_secret=SECRET,
                                  read_port=_Port(), transport=transport,
                                  pending_dir=str(work) if work else None)

    def test_a_gone_page_reply_is_dropped_from_memory_and_not_resent(self):
        sent = []

        def transport(path, payload):
            sent.append(payload)
            return _gone(path, payload)

        executor = self._executor(transport)
        report = executor.submit(_page(), _outcome())
        self.assertFalse(report["ok"] or report["retryable"] or report["resend_pending"])
        self.assertFalse(executor.resend_pending)
        self.assertIsNone(executor.resend_pending_result())
        self.assertEqual(len(sent), 1)

    def test_a_gone_page_reply_is_dropped_from_the_pending_folder(self):
        work = Path(tempfile.mkdtemp(prefix="page_gone_9124_"))
        executor = self._executor(_gone, work)
        executor.submit(_page(), _outcome())
        self.assertEqual([p.name for p in work.iterdir()], [])
        restarted = self._executor(_gone, work)
        self.assertFalse(restarted.load_pending())

    def test_a_page_reply_restored_after_a_restart_is_dropped_the_same_way(self):
        work = Path(tempfile.mkdtemp(prefix="page_gone_9124_"))
        self._executor(_unavailable, work).submit(_page(), _outcome())
        restarted = self._executor(_gone, work)
        self.assertTrue(restarted.load_pending())
        report = restarted.resend_pending_result()
        self.assertFalse(report["resend_pending"])
        self.assertFalse(restarted.resend_pending)
        self.assertEqual([p.name for p in work.iterdir()], [])

    def test_a_temporary_refusal_of_a_page_reply_is_still_resent(self):
        executor = self._executor(_unavailable)
        report = executor.submit(_page(), _outcome())
        self.assertTrue(report["retryable"] and report["resend_pending"])
        self.assertTrue(executor.resend_pending)

    def test_a_gone_answer_does_not_drop_a_result_that_is_not_a_page_reply(self):
        executor = self._executor(_gone)
        report = executor.submit(_page(command_text="Get-Date", output_page=None), _outcome())
        self.assertTrue(report["resend_pending"])
        self.assertTrue(executor.resend_pending)

    def test_a_temporary_refusal_of_another_result_is_still_resent(self):
        executor = self._executor(_unavailable)
        report = executor.submit(_page(command_text="Get-Date", output_page=None), _outcome())
        self.assertTrue(report["retryable"] and report["resend_pending"])


if __name__ == "__main__":
    unittest.main()
