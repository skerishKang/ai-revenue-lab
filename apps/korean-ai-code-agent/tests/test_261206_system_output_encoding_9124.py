"""#9124 10번 — SYSTEM 출력의 혼합 인코딩과 CLIXML을 사람이 읽게 만든다.

The PC captures stdout and stderr as bytes. The bytes that travel on the
result wire (one UTF-8 text, its digest and its byte count) are still the unit
the store, the cursor and the hash use; this module only changes how the text
is chosen and how PowerShell's tagged stderr is unwrapped. #9124-10 adds the
two raw streams beside that text: each stream's bytes, digest and size travel
unchanged and apart, so the store can keep them exactly as captured.

Covers a CP949 line, a UTF-16LE line, both in one output, clean UTF-8, a UTF-8
BOM, one and several CLIXML documents, a broken document, a document over the
parse bound, and a DTD/entity declaration that must not be expanded.
"""
from __future__ import annotations

import base64
import hashlib
import unittest
from types import SimpleNamespace

from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES
from padiem_ai_core.pc_result_text import (
    read_system_shell_streams,
    render_powershell_stderr,
)
from padiem_ai_core.pc_shell_selection import PC_SHELL_STREAMS_PREFIX

from kagent.local_agent_result_payload import result_payload

POWERSHELL_DISPATCH = (
    "$env:PADIEM_MCP_COMMAND_B64=AAAA;$env:PADIEM_MCP_SHELL='powershell';"
    "$env:PADIEM_MCP_SHELL=$env:PADIEM_MCP_SHELL"
)
CLIXML_HEAD = (
    '#< CLIXML\r\n<Objs Version="1.1.0.1" '
    'xmlns="http://schemas.microsoft.com/powershell/2004/04">'
)
CLIXML_TAIL = "</Objs>"


def escaped(text: str) -> str:
    """A CLIXML record writes each UTF-16 code unit as _xHHHH_."""
    return "".join(f"_x{ord(character):04X}_" for character in text)


def clixml(*messages: str) -> bytes:
    records = "".join(f'<S S="Error">{message}</S>' for message in messages)
    return (CLIXML_HEAD + records + CLIXML_TAIL).encode("utf-8")


def frame(stdout: bytes, stderr: bytes) -> bytes:
    return (
        PC_SHELL_STREAMS_PREFIX
        + base64.b64encode(stdout).decode("ascii")
        + ":"
        + base64.b64encode(stderr).decode("ascii")
    ).encode("ascii")


def dispatch(command_text: str = POWERSHELL_DISPATCH):
    return SimpleNamespace(
        kind="command", command_text=command_text,
        dispatch_id="dsp-9124-10", nonce="n" * 32, node_ref="node-fixture",
    )


def outcome(body: bytes, *, exit_code: int = 0):
    return SimpleNamespace(termination="exited", exit_code=exit_code, body=body)


def submitted(body: bytes, *, command_text: str = POWERSHELL_DISPATCH):
    return result_payload(dispatch(command_text), outcome(body))


class MixedCommandOutputTests(unittest.TestCase):
    def test_cp949_korean_is_read(self):
        payload = submitted("한글 파일.txt\r\n".encode("cp949"))
        self.assertEqual(payload["content_utf8"], "한글 파일.txt\r\n")
        self.assertEqual(payload["output_encoding"], "cp949")

    def test_utf16le_korean_is_read(self):
        payload = submitted("우분투\r\n".encode("utf-16-le"))
        self.assertEqual(payload["content_utf8"], "우분투\r\n")
        self.assertEqual(payload["output_encoding"], "utf-16-le")

    def test_one_output_keeps_a_cp949_line_and_a_utf16le_line(self):
        narrow = "디렉터리\r\n"
        wide = "배포판\r\n"
        body = narrow.encode("cp949") + wide.encode("utf-16-le")
        payload = submitted(frame(body, b""))
        self.assertEqual(payload["content_utf8"], narrow + wide)
        self.assertEqual(payload["output_encoding"], "mixed")

    def test_a_utf8_line_is_read_before_the_cp949_fallback(self):
        # CP949 also decodes these UTF-8 bytes, to different letters, so only
        # the strict UTF-8 attempt first keeps the text readable.
        narrow = "café\r\n"
        wide = "배포판\r\n"
        body = narrow.encode("utf-8") + wide.encode("utf-16-le")
        payload = submitted(frame(body, b""))
        self.assertEqual(payload["content_utf8"], narrow + wide)

    def test_clean_utf8_is_unchanged_and_keeps_its_digest(self):
        body = "정상 UTF-8\r\n".encode("utf-8")
        payload = submitted(body)
        self.assertEqual(payload["content_utf8"], body.decode("utf-8"))
        self.assertEqual(payload["content_sha256"], hashlib.sha256(body).hexdigest())
        self.assertNotIn("output_encoding", payload)

    def test_utf8_bom_names_the_encoding_and_is_not_displayed(self):
        body = b"\xef\xbb\xbf" + "한글 BOM\r\n".encode("utf-8")
        payload = submitted(body)
        self.assertEqual(payload["content_utf8"], "한글 BOM\r\n")
        self.assertEqual(payload["output_encoding"], "utf-8-sig")
        self.assertNotIn("\ufeff", payload["content_utf8"])
        expected = "한글 BOM\r\n".encode("utf-8")
        self.assertEqual(payload["content_sha256"], hashlib.sha256(expected).hexdigest())
        self.assertEqual(payload["content_bytes"], len(expected))

    def test_undecodable_bytes_stay_visible_and_the_original_size_is_kept(self):
        body = "한글\r\n".encode("cp949") + b"\xff\r\n"
        payload = submitted(frame(body, b""), command_text=POWERSHELL_DISPATCH)
        self.assertIs(payload["output_encoding_lossy"], True)
        self.assertEqual(payload["output_original_bytes"], len(body))
        self.assertEqual(
            payload["content_sha256"],
            hashlib.sha256(payload["content_utf8"].encode("utf-8")).hexdigest(),
        )


class ClixmlStderrTests(unittest.TestCase):
    def test_one_error_record_is_unwrapped_and_native_bytes_survive(self):
        stderr = b"native-before\r\n" + clixml(escaped("한글 오류") + "\r\n") + b"native-after\r\n"
        self.assertEqual(
            render_powershell_stderr(stderr),
            "native-before\r\n한글 오류\nnative-after\r\n".encode("utf-8"),
        )

    def test_several_documents_are_each_unwrapped(self):
        stderr = clixml("first\r\n") + clixml(escaped("둘째") + "\r\n")
        self.assertEqual(render_powershell_stderr(stderr), "first\n둘째\n".encode("utf-8"))

    def test_a_broken_document_is_left_byte_for_byte(self):
        stderr = b"#< CLIXML\r\n" + CLIXML_HEAD.split("\r\n", 1)[1].encode("utf-8") + b'<S S="Error">cut'
        self.assertEqual(render_powershell_stderr(stderr), stderr)

    def test_a_document_over_the_parse_bound_is_left_byte_for_byte(self):
        document = (
            CLIXML_HEAD
            + '<S S="Error">'
            + "x" * PC_OUTPUT_PART_BYTES
            + "</S>"
            + CLIXML_TAIL
        ).encode("utf-8")
        self.assertGreater(len(document), PC_OUTPUT_PART_BYTES)
        self.assertEqual(render_powershell_stderr(document), document)

    def test_a_dtd_or_entity_declaration_is_never_expanded(self):
        document = (
            '#< CLIXML\r\n<!DOCTYPE Objs [<!ENTITY a "boom">]>'
            '<Objs xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<S S="Error">&a;</S></Objs>'
        ).encode("ascii")
        self.assertEqual(render_powershell_stderr(document), document)

    def test_the_error_text_reaches_the_result_without_the_marker(self):
        stderr = clixml(escaped("한글 오류") + "\r\n")
        payload = submitted(frame(b"stdout\r\n", stderr))
        self.assertIn("한글 오류", payload["content_utf8"])
        self.assertIn("stdout", payload["content_utf8"])
        self.assertNotIn("#< CLIXML", payload["content_utf8"])
        self.assertNotIn("<Objs", payload["content_utf8"])
        self.assertEqual(
            payload["content_sha256"],
            hashlib.sha256(payload["content_utf8"].encode("utf-8")).hexdigest(),
        )


class RawBytePreservationTests(unittest.TestCase):
    def test_the_captured_frame_is_unpacked_byte_for_byte(self):
        stdout = "한글 파일.txt\r\n".encode("cp949")
        stderr = b"native\r\n" + clixml(escaped("오류") + "\r\n")
        self.assertEqual(read_system_shell_streams(frame(stdout, stderr) + b"\r\n"),
                         (stdout, stderr))

    def test_the_wire_digest_and_size_describe_the_submitted_utf8(self):
        stdout = "한글\r\n".encode("cp949")
        stderr = clixml("boom\r\n")
        payload = submitted(frame(stdout, stderr))
        sent = payload["content_utf8"].encode("utf-8")
        self.assertEqual(payload["content_sha256"], hashlib.sha256(sent).hexdigest())
        self.assertEqual(payload["content_bytes"], len(sent))


class StreamPreservation9124Tests(unittest.TestCase):
    """#9124-10 a~e: raw stream bytes ride the wire unchanged, apart."""

    def _streams(self, payload):
        return (
            base64.b64decode(payload["stdout_b64"], validate=True),
            base64.b64decode(payload["stderr_b64"], validate=True),
        )

    def test_a_cp949_stdout_is_preserved_byte_for_byte(self):
        stdout = "한글 파일.txt\r\n".encode("cp949")
        payload = submitted(frame(stdout, b""))
        self.assertEqual(payload["content_utf8"], "한글 파일.txt\r\n")
        self.assertEqual(self._streams(payload), (stdout, b""))
        self.assertEqual(payload["stdout_sha256"], hashlib.sha256(stdout).hexdigest())
        self.assertEqual(payload["stdout_bytes"], len(stdout))
        self.assertEqual(payload["stderr_bytes"], 0)

    def test_b_utf16le_with_and_without_bom_is_preserved_and_read(self):
        for body in (
            "우분투\r\n".encode("utf-16-le"),
            b"\xff\xfe" + "우분투\r\n".encode("utf-16-le"),
        ):
            with self.subTest(body=body[:4]):
                payload = submitted(frame(body, b""))
                self.assertEqual(payload["content_utf8"], "우분투\r\n")
                self.assertEqual(payload["output_encoding"], "utf-16-le")
                self.assertEqual(self._streams(payload), (body, b""))

    def test_b_utf16le_tail_without_lf_or_bom_is_read(self):
        body = "우분투".encode("utf-16-le")
        payload = submitted(frame(body, b""))
        self.assertEqual(payload["content_utf8"], "우분투")
        self.assertEqual(payload["output_encoding"], "utf-16-le")
        self.assertNotIn("output_encoding_lossy", payload)
        self.assertEqual(self._streams(payload), (body, b""))

    def test_c_mixed_cp949_and_utf16le_tail_keep_each_line(self):
        stdout = "디렉터리\r\n".encode("cp949") + "배포판".encode("utf-16-le")
        payload = submitted(frame(stdout, b""))
        self.assertEqual(payload["content_utf8"], "디렉터리\r\n배포판")
        self.assertEqual(payload["output_encoding"], "mixed")
        self.assertEqual(self._streams(payload), (stdout, b""))

    def test_d_clixml_stderr_is_rendered_for_display_and_kept_raw(self):
        stdout = "정상\r\n".encode("cp949")
        stderr = clixml(escaped("한글 오류") + "\r\n")
        payload = submitted(frame(stdout, stderr))
        self.assertIn("한글 오류", payload["content_utf8"])
        self.assertNotIn("#< CLIXML", payload["content_utf8"])
        self.assertEqual(self._streams(payload), (stdout, stderr))

    def test_d_plain_clixml_body_is_rendered_for_display(self):
        body = clixml(escaped("한글 오류") + "\r\n")
        payload = submitted(body, command_text="wsl -l -q")
        self.assertEqual(payload["content_utf8"], "한글 오류\n")
        self.assertNotIn("stdout_b64", payload)

    def test_e_alternating_streams_stay_apart_and_whole(self):
        stdout = "출력1\r\n출력2\r\n".encode("cp949")
        stderr = "오류1\r\n오류2\r\n".encode("cp949")
        payload = submitted(frame(stdout, stderr))
        self.assertEqual(self._streams(payload), (stdout, stderr))
        self.assertEqual(payload["content_utf8"], "출력1\r\n출력2\r\n오류1\r\n오류2\r\n")

    def test_outcome_streams_ride_when_the_lane_supplies_them(self):
        stdout = "한글\r\n".encode("cp949")
        stderr = b"boom\r\n"
        outcome = SimpleNamespace(
            termination="exited", exit_code=1, body=stdout + stderr,
            stream_stdout=stdout, stream_stderr=stderr,
        )
        payload = result_payload(dispatch("user helper material"), outcome)
        self.assertEqual(self._streams(payload), (stdout, stderr))
        self.assertEqual(payload["content_utf8"], "한글\r\nboom\r\n")

    def test_oversize_stream_omits_b64_but_keeps_size_and_digest(self):
        # #9124-10 follow-up: over the shared 6 MB wire envelope the executor
        # stops carrying the bytes; size and digest still ride the wire.
        from kagent.local_agent_meshcentral_private_reader import MAX_READ_ENVELOPE_BYTES

        stdout = b"x" * (MAX_READ_ENVELOPE_BYTES + 1)
        payload = submitted(frame(stdout, b"err"))
        self.assertNotIn("stdout_b64", payload)
        self.assertEqual(payload["stdout_bytes"], len(stdout))
        self.assertEqual(
            payload["stdout_sha256"], hashlib.sha256(stdout).hexdigest())
        self.assertEqual(
            base64.b64decode(payload["stderr_b64"], validate=True), b"err")
        self.assertEqual(payload["content_bytes"], len(stdout) + len(b"err"))


if __name__ == "__main__":
    unittest.main()
