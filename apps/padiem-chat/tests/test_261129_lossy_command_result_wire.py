"""#39 — the server accepts the lossy-output keys and says so in the message.

The executor sends output_encoding_lossy and output_original_bytes only for a
command whose output was not UTF-8. They are optional on the result wire, and
the command message head reports the replacement and the original byte count.
"""
import base64
import hashlib
import unittest

from app import oracle_mesh_contract as contract
from app import oracle_mesh_result_projection as projection


class LossyCommandResultWireTests(unittest.TestCase):
    def test_lossy_keys_are_optional_result_keys(self):
        self.assertTrue({"output_encoding_lossy", "output_original_bytes"}
                        <= contract._RESULT_OPTIONAL_KEYS)
        self.assertFalse({"output_encoding_lossy", "output_original_bytes"}
                         & contract._RESULT_KEYS)

    def test_command_head_reports_replacement_and_original_bytes(self):
        dispatch = {"command_text": "hostname.exe"}
        wire = {"termination": "exited", "exit_code": 0,
                "output_encoding_lossy": True, "output_original_bytes": 17}
        head = "\n".join(projection._command_header(dispatch, wire))
        self.assertIn("\ufffd", head)
        self.assertIn("17바이트", head)

    def test_mixed_output_passes_existing_digest_check_and_reports_replacement(self):
        text = "디렉터리\r\n우분투\r\nnote\\x00:\ufffd\r\n"
        submitted = text.encode("utf-8")
        wire = {
            "termination": "exited", "exit_code": 0,
            "content_utf8": text, "content_bytes": len(submitted),
            "content_sha256": hashlib.sha256(submitted).hexdigest(),
            "output_encoding": "mixed", "output_encoding_lossy": True,
            "output_original_bytes": 30,
        }
        dispatch = {"command_text": "sample"}
        self.assertEqual(projection._verified_result_text(dispatch, wire), text)
        tampered = {**wire, "content_utf8": text.replace("note", "fake")}
        self.assertIsNone(projection._verified_result_text(dispatch, tampered))
        head = "\n".join(projection._command_header(dispatch, wire))
        self.assertIn("여러 인코딩", head)
        self.assertIn("\ufffd", head)
        self.assertIn("30바이트", head)

    def test_command_head_is_unchanged_for_plain_output(self):
        dispatch = {"command_text": "hostname.exe"}
        wire = {"termination": "exited", "exit_code": 0}
        head = "\n".join(projection._command_header(dispatch, wire))
        self.assertNotIn("\ufffd", head)
        self.assertNotIn("인코딩", head)

    # #9124-10: the raw streams are optional wire keys, verified whole.
    def _stream_wire(self, stdout, stderr):
        wire = {}
        for name, raw in (("stdout", stdout), ("stderr", stderr)):
            wire[name + "_b64"] = base64.b64encode(raw).decode("ascii")
            wire[name + "_sha256"] = hashlib.sha256(raw).hexdigest()
            wire[name + "_bytes"] = len(raw)
        return wire

    def test_stream_keys_are_optional_result_keys(self):
        self.assertTrue(contract._RESULT_STREAM_KEYS <= contract._RESULT_OPTIONAL_KEYS)
        self.assertFalse(contract._RESULT_STREAM_KEYS & contract._RESULT_KEYS)

    def test_verified_streams_return_the_raw_bytes_apart(self):
        stdout = "한글\r\n".encode("cp949")
        stderr = b"#< CLIXML\r\n<Objs/>"
        wire = self._stream_wire(stdout, stderr)
        self.assertEqual(projection._verified_result_streams(wire), (stdout, stderr, None))

    def test_absent_streams_verify_as_absent(self):
        self.assertEqual(
            projection._verified_result_streams({"termination": "exited"}),
            (None, None, None),
        )

    def test_tampered_or_half_present_streams_are_dropped_not_refused(self):
        stdout = "한글\r\n".encode("cp949")
        wire = self._stream_wire(stdout, b"err\r\n")
        tampered = {**wire, "stderr_sha256": hashlib.sha256(b"other").hexdigest()}
        self.assertEqual(
            projection._verified_result_streams(tampered), (stdout, None, "digest_mismatch"))
        half = {key: value for key, value in wire.items() if not key.startswith("stderr")}
        self.assertEqual(
            projection._verified_result_streams(half), (stdout, None, "half_present"))
        wrong_size = {**wire, "stdout_bytes": len(stdout) + 1}
        self.assertEqual(
            projection._verified_result_streams(wrong_size), (None, b"err\r\n", "size_mismatch"))

    def test_b64_less_pair_is_too_large_and_dropped(self):
        wire = {
            "stdout_sha256": hashlib.sha256(b"x" * 10).hexdigest(),
            "stdout_bytes": 6_000_001,
            "stderr_sha256": hashlib.sha256(b"y" * 10).hexdigest(),
            "stderr_bytes": 6_000_002,
        }
        self.assertEqual(
            projection._verified_result_streams(wire), (None, None, "too_large"))


if __name__ == "__main__":
    unittest.main()
