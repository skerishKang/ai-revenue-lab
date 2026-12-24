"""#30: a whole-file pc_read of a UTF-16 log is text, not a binary refusal.

PowerShell 5.1 writes ``>``/``Out-File`` output as UTF-16LE, so the common
Windows log is a BOM-led text file that does not decode as UTF-8. The executor
now decodes any of the three text BOMs and answers UTF-8 without the BOM; a
file that starts with no BOM keeps the existing judgement (UTF-8 text, an image
envelope for png/jpeg/gif/webp, otherwise ``binary_not_supported``).

Offline: a stub read port feeds the bytes; no MeshCentral, no queue.
"""
from __future__ import annotations

import unittest

from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch,
    OracleMeshExecutor,
    PC_FILE_BINARY_NOT_SUPPORTED_MARKER,
    PC_IMAGE_ENVELOPE_PREFIX,
)
from padiem_ai_core.pc_file_result import _bom_decoded_text

SECRET = "deployment-channel-secret-value-261129"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
FILE_PATH = "C:\\Users\\limone\\cgi-work\\build.log"

KOREAN = "빌드 로그\n두 번째 줄\n"


class _FixedPort:
    def __init__(self, body: bytes):
        self.body = body

    def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=None):
        return self.body


def _read_outcome(body: bytes):
    executor = OracleMeshExecutor(
        chat_origin="https://chat.padiem.net", channel_secret=SECRET,
        read_port=_FixedPort(body), timeout_seconds=None,
    )
    return executor._execute_read(OracleMeshDispatch(
        dispatch_id="dsp-30", nonce="n" * 32, node_ref=NODE,
        file_path=FILE_PATH, command_id="cmd-30", run_id="run-30",
    ))


class Utf16ReadTests(unittest.TestCase):
    def test_a_utf16le_bom_file_answers_utf8_text(self):
        outcome = _read_outcome(b"\xff\xfe" + KOREAN.encode("utf-16-le"))
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.body, KOREAN.encode("utf-8"))

    def test_a_utf16be_bom_file_answers_utf8_text(self):
        outcome = _read_outcome(b"\xfe\xff" + KOREAN.encode("utf-16-be"))
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.body, KOREAN.encode("utf-8"))

    def test_a_utf8_bom_is_not_part_of_the_text(self):
        outcome = _read_outcome(b"\xef\xbb\xbf" + KOREAN.encode("utf-8"))
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.body, KOREAN.encode("utf-8"))

    def test_plain_utf8_is_unchanged(self):
        outcome = _read_outcome(KOREAN.encode("utf-8"))
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.body, KOREAN.encode("utf-8"))

    def test_a_truncated_utf16_file_is_not_called_text(self):
        # A BOM with an odd byte after it cannot be UTF-16; the refusal keeps
        # its existing wording instead of pretending a decode happened.
        outcome = _read_outcome(b"\xff\xfe" + KOREAN.encode("utf-16-le") + b"\x41")
        self.assertEqual(outcome.exit_code, 1)
        self.assertEqual(outcome.body, PC_FILE_BINARY_NOT_SUPPORTED_MARKER.encode("utf-8"))

    def test_a_bomless_binary_is_still_refused(self):
        outcome = _read_outcome(b"\xc3\x28\x00binary")
        self.assertEqual(outcome.exit_code, 1)
        self.assertEqual(outcome.body, PC_FILE_BINARY_NOT_SUPPORTED_MARKER.encode("utf-8"))

    def test_an_image_is_still_the_image_envelope(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        outcome = _read_outcome(png)
        self.assertEqual(outcome.exit_code, 0)
        self.assertTrue(outcome.body.decode("utf-8").startswith(PC_IMAGE_ENVELOPE_PREFIX))


class BomDecodeTests(unittest.TestCase):
    def test_a_bomless_body_is_left_to_the_existing_rule(self):
        self.assertIsNone(_bom_decoded_text(b"plain text"))
        self.assertIsNone(_bom_decoded_text(b""))

    def test_an_empty_bom_only_file_is_empty_text(self):
        self.assertEqual(_bom_decoded_text(b"\xff\xfe"), (b"", "utf-16-le"))

    def test_the_encoding_is_named(self):
        self.assertEqual(_bom_decoded_text(b"\xef\xbb\xbfhi"), (b"hi", "utf-8"))
        self.assertEqual(
            _bom_decoded_text(b"\xfe\xff\x00h"), (b"h", "utf-16-be"),
        )


if __name__ == "__main__":
    unittest.main()
