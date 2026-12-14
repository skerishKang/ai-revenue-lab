"""#107 — a PC file read names whether its bytes were an image.

The server (#9920) trusts ``content_is_image`` on a read result when the
executor sends it and falls back to the envelope-prefix heuristic when it
does not. These checks drive the real executor read lane with an injected
port over temporary bytes only: a small PNG reads as an image, a text file
that merely starts with the image-envelope prefix reads as text, and the
verdict survives the pending store across a restart. No installed helper
or executor binary is launched.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from kagent.local_agent_oracle_mesh_executor import (
    PC_IMAGE_ENVELOPE_PREFIX, OracleMeshDispatch, OracleMeshExecutor,
    OracleMeshExecutionOutcome,
)
from kagent.local_agent_result_payload import result_payload

SECRET = "deployment-channel-secret-value-261017"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class _Port:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=None) -> bytes:  # noqa: D102
        del node_ref, file_path, timeout_seconds, max_bytes
        return self.data


def _dispatch(**overrides) -> OracleMeshDispatch:
    fields = dict(
        dispatch_id="dsp-107", nonce="n" * 32, node_ref=NODE,
        file_path="C:\\ProgramData\\Padiem\\report.bin",
        command_id="cmd-107", run_id="run-107",
    )
    fields.update(overrides)
    return OracleMeshDispatch(**fields)


def _executor_with(data: bytes, **kwargs) -> OracleMeshExecutor:
    return OracleMeshExecutor(
        chat_origin="https://chat.padiem.net",
        channel_secret=SECRET,
        read_port=_Port(data),
        **kwargs,
    )


class ReadVerdictTests(unittest.TestCase):
    def test_small_png_read_is_marked_as_image(self):
        executor = _executor_with(PNG_BYTES)
        dispatch = _dispatch()
        outcome = executor._execute_read(dispatch)
        self.assertEqual(outcome.exit_code, 0)
        self.assertIs(outcome.content_is_image, True)
        payload = result_payload(dispatch, outcome)
        self.assertIs(payload["content_is_image"], True)

    def test_text_starting_with_the_image_prefix_is_not_an_image(self):
        # The verdict comes from the source bytes (magic sniffing), never
        # from the resulting text: a text file whose first characters happen
        # to be the envelope prefix must still read as text.
        data = (PC_IMAGE_ENVELOPE_PREFIX + "image/png:AAAA").encode("utf-8")
        executor = _executor_with(data)
        dispatch = _dispatch()
        outcome = executor._execute_read(dispatch)
        self.assertEqual(outcome.exit_code, 0)
        self.assertIs(outcome.content_is_image, False)
        payload = result_payload(dispatch, outcome)
        self.assertIs(payload["content_is_image"], False)

    def test_plain_and_bom_text_reads_are_not_images(self):
        for data in ("hello\n".encode("utf-8"), b"\xff\xfe" + "hi\n".encode("utf-16-le")):
            executor = _executor_with(data)
            dispatch = _dispatch()
            outcome = executor._execute_read(dispatch)
            self.assertEqual(outcome.exit_code, 0)
            self.assertIs(outcome.content_is_image, False)

    def test_command_results_never_carry_the_flag(self):
        dispatch = _dispatch(kind="command", command_text="echo hi")
        outcome = OracleMeshExecutionOutcome(
            termination="exited", exit_code=0, body=b"hi\r\n", content_is_image=True,
        )
        payload = result_payload(dispatch, outcome)
        self.assertNotIn("content_is_image", payload)


class PendingRoundtripTests(unittest.TestCase):
    def _held_executor(self, workdir: Path, outcome) -> OracleMeshExecutor:
        def transport(path, payload):
            return 503, {"ok": False}

        executor = OracleMeshExecutor(
            chat_origin="https://chat.padiem.net",
            channel_secret=SECRET,
            read_port=_Port(b""),
            transport=transport,
            pending_dir=str(workdir),
        )
        executor.submit(_dispatch(), outcome)
        return executor

    def test_flag_survives_restart_and_resend(self):
        with tempfile.TemporaryDirectory(prefix="oracle_imageflag_107_") as tmp:
            workdir = Path(tmp)
            self._held_executor(workdir, OracleMeshExecutionOutcome(
                termination="exited", exit_code=0, body=b"abc", content_is_image=True,
            ))
            sent = []

            def transport(path, payload):
                sent.append(dict(payload))
                return 200, {"ok": True}

            second = OracleMeshExecutor(
                chat_origin="https://chat.padiem.net",
                channel_secret=SECRET,
                read_port=_Port(b""),
                transport=transport,
                pending_dir=str(workdir),
            )
            self.assertTrue(second.load_pending())
            self.assertIs(second._pending[1].content_is_image, True)
            second.resend_pending_result()
            self.assertIs(sent[0]["content_is_image"], True)

    def test_legacy_manifest_without_the_flag_loads_as_none(self):
        with tempfile.TemporaryDirectory(prefix="oracle_imageflag_107_") as tmp:
            workdir = Path(tmp)
            self._held_executor(workdir, OracleMeshExecutionOutcome(
                termination="exited", exit_code=0, body=b"abc",
            ))
            second = OracleMeshExecutor(
                chat_origin="https://chat.padiem.net",
                channel_secret=SECRET,
                read_port=_Port(b""),
                pending_dir=str(workdir),
            )
            self.assertTrue(second.load_pending())
            self.assertIsNone(second._pending[1].content_is_image)

    def test_non_bool_flag_in_manifest_is_quarantined(self):
        with tempfile.TemporaryDirectory(prefix="oracle_imageflag_107_") as tmp:
            workdir = Path(tmp)
            self._held_executor(workdir, OracleMeshExecutionOutcome(
                termination="exited", exit_code=0, body=b"abc", content_is_image=True,
            ))
            meta_path = workdir / "pending-result.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["content_is_image"] = 1
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            second = OracleMeshExecutor(
                chat_origin="https://chat.padiem.net",
                channel_secret=SECRET,
                read_port=_Port(b""),
                pending_dir=str(workdir),
            )
            self.assertFalse(second.load_pending())


if __name__ == "__main__":
    unittest.main()
