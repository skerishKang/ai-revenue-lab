"""#39 — a command whose output is not UTF-8 is submitted, not held.

CP949 is decoded and genuinely undecodable bytes are shown as U+FFFD; the
result keeps its termination and exit code, and the wire says the text was
altered and how many original bytes there were. A read is the file's own bytes
and stays quarantined, never altered. The transport is injected; no channel.
"""
from __future__ import annotations

import hashlib
import unittest
from types import SimpleNamespace

from kagent.local_agent_meshcentral_private_reader import MAX_READ_ENVELOPE_BYTES
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch, OracleMeshExecutionOutcome, OracleMeshExecutor,
)

SECRET = "deployment-channel-secret-value-261129"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
PLAIN_KEYS = {
    "dispatch_id", "nonce", "node_ref", "termination", "exit_code",
    "content_utf8", "content_sha256", "content_bytes",
}


class _NoRead:
    def read_bytes(
        self, *, node_ref: str, file_path: str, timeout_seconds: int,
        max_bytes: int | None = MAX_READ_ENVELOPE_BYTES,
    ) -> bytes:  # pragma: no cover - never reached
        raise AssertionError("a submit must not read the PC")


def _dispatch(kind: str = "command") -> OracleMeshDispatch:
    return OracleMeshDispatch(
        dispatch_id="dsp-39", nonce="n" * 32, node_ref=NODE,
        file_path="C:\\temp\\out.txt", command_id="cmd-39", run_id="run-39",
        kind=kind, command_text="hostname.exe",
    )


def _submit(body: bytes, *, exit_code: int = 0, kind: str = "command"):
    seen: list[tuple[str, dict]] = []

    def transport(path, payload):
        seen.append((path, payload))
        return 200, {"ok": True}

    executor = OracleMeshExecutor(
        chat_origin="https://chat.padiem.net", channel_secret=SECRET,
        read_port=_NoRead(), transport=transport,
    )
    outcome = OracleMeshExecutionOutcome(
        termination="exited", exit_code=exit_code, body=body,
    )
    result = executor.submit(_dispatch(kind), outcome)
    return result, seen


class LossyCommandResultTests(unittest.TestCase):
    def test_cp949_korean_output_is_submitted_without_replacements(self):
        expected = "안녕하세요 PC\r\n"
        body = expected.encode("cp949")
        result, seen = _submit(body)
        self.assertNotIn("quarantined", result)
        self.assertEqual(len(seen), 1)
        path, payload = seen[0]
        self.assertTrue(path.endswith("/result") or "result" in path)
        self.assertEqual(payload["termination"], "exited")
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(payload["content_utf8"], expected)
        self.assertEqual(payload["output_encoding"], "cp949")
        self.assertNotIn("output_encoding_lossy", payload)
        self.assertNotIn("output_original_bytes", payload)
        submitted = payload["content_utf8"].encode("utf-8")
        self.assertEqual(payload["content_bytes"], len(submitted))
        self.assertEqual(payload["content_sha256"], hashlib.sha256(submitted).hexdigest())

    def test_broken_utf8_keeps_the_exit_code_and_the_surrounding_text(self):
        body = b"line1\n\xff\xfe\nline3"
        _result, seen = _submit(body, exit_code=1)
        payload = seen[0][1]
        self.assertEqual(payload["exit_code"], 1)
        self.assertEqual(payload["content_utf8"], "line1\n\ufffd\ufffd\nline3")
        self.assertIs(payload["output_encoding_lossy"], True)
        self.assertEqual(payload["output_original_bytes"], len(body))

    def test_valid_utf8_output_is_sent_unchanged_with_no_lossy_keys(self):
        body = "정상 UTF-8\r\n".encode("utf-8")
        _result, seen = _submit(body)
        payload = seen[0][1]
        self.assertEqual(set(payload), PLAIN_KEYS)
        self.assertEqual(payload["content_utf8"], body.decode("utf-8"))
        self.assertEqual(payload["content_sha256"], hashlib.sha256(body).hexdigest())

    def test_empty_output_is_sent_without_lossy_keys(self):
        _result, seen = _submit(b"")
        payload = seen[0][1]
        self.assertEqual(set(payload), PLAIN_KEYS)
        self.assertEqual(payload["content_utf8"], "")
        self.assertEqual(payload["content_bytes"], 0)

    def test_read_bytes_that_are_not_utf8_are_still_quarantined(self):
        result, seen = _submit(b"\xff\xfe invalid", kind="read")
        self.assertTrue(result.get("quarantined"))
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
