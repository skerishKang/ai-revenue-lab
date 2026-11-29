"""#39 — the server accepts the lossy-output keys and says so in the message.

The executor sends output_encoding_lossy and output_original_bytes only for a
command whose output was not UTF-8. They are optional on the result wire, and
the command message head reports the replacement and the original byte count.
"""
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

    def test_command_head_is_unchanged_for_plain_output(self):
        dispatch = {"command_text": "hostname.exe"}
        wire = {"termination": "exited", "exit_code": 0}
        head = "\n".join(projection._command_header(dispatch, wire))
        self.assertNotIn("\ufffd", head)
        self.assertNotIn("인코딩", head)


if __name__ == "__main__":
    unittest.main()
