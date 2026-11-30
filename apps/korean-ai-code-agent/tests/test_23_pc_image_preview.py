"""#23: approved remote image preview fallback and encoded JPEG parsing."""
from __future__ import annotations

import base64
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kagent.local_agent_pc_image_preview import preview_script, preview_bytes
from kagent.local_agent_meshcentral_private_reader import MeshCentralReadRefused
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshExecutor, OracleMeshDispatch, PC_IMAGE_ENVELOPE_PREFIX,
)


class PreviewFallbackTests(unittest.TestCase):
    def test_preview_script_escapes_apostrophe_and_does_not_write_file(self):
        script = preview_script(r"C:\Images\owner's.png")
        self.assertIn("owner''s.png", script)
        self.assertIn("PADIEM_PC_PREVIEW=image/jpeg:", script)
        self.assertNotIn("SaveAs", script)

    def test_preview_parser_accepts_tagged_jpeg_only(self):
        jpeg = bytes((0xFF, 0xD8, 0xFF)) + b"fixture"
        line = b"other output" + bytes((13, 10)) + b"PADIEM_PC_PREVIEW=image/jpeg:" + base64.b64encode(jpeg)
        self.assertEqual(preview_bytes(line), jpeg)
        self.assertIsNone(preview_bytes(b"output with no image"))
        self.assertIsNone(preview_bytes(b"PADIEM_PC_PREVIEW=image/jpeg:!not-base64!"))

    def test_failed_download_falls_back_to_verified_pc_preview(self):
        jpeg = bytes((0xFF, 0xD8, 0xFF)) + b"fixture-image"
        class FailingRead:
            def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=None):
                del node_ref, file_path, timeout_seconds, max_bytes
                raise MeshCentralReadRefused("download stopped")
        class Commands:
            def __init__(self):
                self.calls = []
            def run_command(self, **kwargs):
                self.calls.append(kwargs)
                return SimpleNamespace(
                    termination="no_exit_code",
                    output=b"PADIEM_PC_PREVIEW=image/jpeg:" + base64.b64encode(jpeg),
                )
        commands = Commands()
        executor = OracleMeshExecutor(
            chat_origin="https://chat.padiem.net",
            channel_secret="deployment-channel-secret-value-261017",
            read_port=FailingRead(), command_port=commands,
            timeout_seconds=None, read_single_roundtrip=False,
        )
        executor._pc_reparse_check = lambda **_kwargs: (False, None, None)
        dispatch = OracleMeshDispatch(
            dispatch_id="dsp-23", nonce="n" * 32,
            node_ref="wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp",
            granted_root=r"C:\Images",
            file_path=r"C:\Images\image.png",
            command_id="cmd-23", run_id="run-23",
        )
        with patch("kagent.local_agent_oracle_mesh_executor.walk_hits_reparse_point", return_value=False):
            outcome = executor._execute_read(dispatch)
        self.assertEqual(outcome.exit_code, 0)
        self.assertTrue(outcome.body.startswith(
            (PC_IMAGE_ENVELOPE_PREFIX + "image/jpeg:").encode("ascii")
        ))
        self.assertEqual(base64.b64decode(outcome.body.split(b":", 2)[2]), jpeg)
        self.assertEqual(len(commands.calls), 1)


if __name__ == "__main__":
    unittest.main()
