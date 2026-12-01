"""#42 — Windows UTF-16 command output is sent as UTF-8, not rejected as bytes.

`wsl -l -q` answers in UTF-16LE, so its text carries a NUL in every other byte.
Sent as-is, the server's control-character rejection dropped the output and the
run ended as an integrity mismatch. The executor now reads that shape as UTF-16
and sends the text as UTF-8, with one value behind the text, its digest and its
byte count, and names the encoding the PC used.

The transport is injected; no channel is involved and nothing is read.
"""
from __future__ import annotations

import hashlib
import unittest

from kagent.local_agent_meshcentral_private_reader import MAX_READ_ENVELOPE_BYTES
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch,
    OracleMeshExecutionOutcome,
    OracleMeshExecutor,
)

SECRET = "deployment-channel-secret-value-261129"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"


class _NoRead:
    def read_bytes(
        self, *, node_ref: str, file_path: str, timeout_seconds: int,
        max_bytes: int | None = MAX_READ_ENVELOPE_BYTES,
    ) -> bytes:  # pragma: no cover - a submit must not read
        raise AssertionError("a submit must not read the PC")


def _dispatch(kind: str = "command") -> OracleMeshDispatch:
    return OracleMeshDispatch(
        dispatch_id="dsp-42", nonce="n" * 32, node_ref=NODE,
        file_path="C:\\temp\\out.txt", command_id="cmd-42", run_id="run-42",
        kind=kind, command_text="wsl -l -q",
    )


def _submit(body: bytes, *, exit_code: int = 0) -> dict:
    seen: list[dict] = []

    def transport(path, payload):
        seen.append(payload)
        return 200, {"ok": True}

    executor = OracleMeshExecutor(
        chat_origin="https://chat.padiem.net", channel_secret=SECRET,
        read_port=_NoRead(), transport=transport,
    )
    outcome = OracleMeshExecutionOutcome(
        termination="exited", exit_code=exit_code, body=body,
    )
    result = executor.submit(_dispatch(), outcome)
    if not seen:
        raise AssertionError(f"nothing was submitted: {result}")
    return seen[0]


class Utf16CommandResultTests(unittest.TestCase):
    def test_wsl_style_utf16le_output_arrives_as_the_text_the_pc_printed(self):
        body = "Ubuntu\r\n".encode("utf-16le")
        payload = _submit(body)

        self.assertEqual(payload["content_utf8"], "Ubuntu\r\n")
        submitted = "Ubuntu\r\n".encode("utf-8")
        self.assertEqual(payload["content_bytes"], len(submitted))
        self.assertEqual(payload["content_sha256"], hashlib.sha256(submitted).hexdigest())
        self.assertEqual(payload["output_encoding"], "utf-16-le")
        self.assertNotIn("output_encoding_lossy", payload)
        self.assertNotIn("\x00", payload["content_utf8"])
        self.assertEqual(payload["termination"], "exited")
        self.assertEqual(payload["exit_code"], 0)

    def test_a_bom_names_the_byte_order_and_does_not_reach_the_text(self):
        for body, name in (
            ("Ubuntu\r\n".encode("utf-16"), "utf-16-le"),
            (b"\xfe\xff" + "Ubuntu\r\n".encode("utf-16-be"), "utf-16-be"),
        ):
            payload = _submit(body)
            self.assertEqual(payload["content_utf8"], "Ubuntu\r\n", name)
            self.assertEqual(payload["output_encoding"], name)
            self.assertNotIn("\ufeff", payload["content_utf8"])
            self.assertEqual(
                payload["content_sha256"],
                hashlib.sha256("Ubuntu\r\n".encode("utf-8")).hexdigest(),
            )

    def test_korean_utf16_output_keeps_its_letters(self):
        body = "우분투\r\n".encode("utf-16le")
        payload = _submit(body)
        self.assertEqual(payload["content_utf8"], "우분투\r\n")
        self.assertEqual(payload["output_encoding"], "utf-16-le")

    def test_mixed_cp949_and_bomless_utf16le_keep_each_line_and_wire_digest(self):
        for narrow, wide in (
            ("디렉터리\r\n", "우분투\r\r\n"),
            ("한글A\n", "배포판\n"),
        ):
            with self.subTest(narrow=narrow, wide=wide):
                body = narrow.encode("cp949") + wide.encode("utf-16-le")
                payload = _submit(body)
                expected = narrow + wide
                self.assertEqual(payload["content_utf8"], expected)
                self.assertEqual(payload["output_encoding"], "mixed")
                self.assertNotIn("output_encoding_lossy", payload)
                submitted = expected.encode("utf-8")
                self.assertEqual(payload["content_sha256"], hashlib.sha256(submitted).hexdigest())
                self.assertEqual(payload["content_bytes"], len(submitted))
                self.assertEqual(payload["exit_code"], 0)

    def test_mixed_command_keeps_unreadable_bytes_visible(self):
        narrow = "디렉터리\r\n"
        wide = "우분투\r\n"
        body = narrow.encode("cp949") + wide.encode("utf-16-le") + b"note\x00:\xff\r\n"
        payload = _submit(body, exit_code=1)
        expected = narrow + wide + "note\\x00:\ufffd\r\n"
        self.assertEqual(payload["content_utf8"], expected)
        self.assertEqual(payload["output_encoding"], "mixed")
        self.assertIs(payload["output_encoding_lossy"], True)
        self.assertEqual(payload["output_original_bytes"], len(body))
        self.assertEqual(payload["exit_code"], 1)
        self.assertEqual(payload["content_bytes"], len(expected.encode("utf-8")))
        self.assertEqual(payload["content_sha256"], hashlib.sha256(expected.encode("utf-8")).hexdigest())

    def test_plain_utf8_output_is_still_sent_unchanged(self):
        body = "정상 UTF-8\r\n".encode("utf-8")
        payload = _submit(body)
        self.assertNotIn("output_encoding", payload)
        self.assertNotIn("output_encoding_lossy", payload)
        self.assertEqual(payload["content_utf8"], body.decode("utf-8"))
        self.assertEqual(payload["content_bytes"], len(body))
        self.assertEqual(payload["content_sha256"], hashlib.sha256(body).hexdigest())

    def test_bytes_that_are_neither_keep_the_39_replacement_path(self):
        body = b"\xff\xfe not enough \xff"
        payload = _submit(body, exit_code=1)
        self.assertNotIn("output_encoding", payload)
        self.assertIs(payload["output_encoding_lossy"], True)
        self.assertEqual(payload["output_original_bytes"], len(body))
        self.assertEqual(payload["exit_code"], 1)
        submitted = payload["content_utf8"].encode("utf-8")
        self.assertEqual(payload["content_bytes"], len(submitted))
        self.assertEqual(payload["content_sha256"], hashlib.sha256(submitted).hexdigest())


if __name__ == "__main__":
    unittest.main()
