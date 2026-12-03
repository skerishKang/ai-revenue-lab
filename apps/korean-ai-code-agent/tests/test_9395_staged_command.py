"""#9395 큰 명령은 조각으로 PC 에 보내 이어 붙여 실행한다 — 200KB·500KB·2MB 한글 쓰기 스크립트.

물리 한도(OS 인자 하나 131,072바이트) 때문에 한 번에 못 가는 명령이 거부되지 않고, 조각마다 한 번의 콘솔 왕복으로
가서 PC 에서 이어 붙고 SHA-256 으로 확인된 뒤 원본 그대로 실행되는지 본다. PC 는 가짜 실행기(파일 하나)로 흉내 낸다.
"""
from __future__ import annotations

import base64
import hashlib
import math
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from kagent.local_agent_meshcentral_command_port import (
    ENVELOPE_PREFIX, EXIT_SENTINEL, MeshCentralCliCommandPort, MeshCentralCommandRefused,
    _MAX_ARGV_ELEMENT_BYTES,
)
from kagent import local_agent_meshcentral_staged_command as staged

NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
_INNER = re.compile(r"& \{ (?P<body>.*) \} 2>&1", re.S)
_TAG = re.compile(r"dsp_[0-9a-f]{16,64}:[0-9a-f]{16,64}")


class _Done:
    def __init__(self, stdout=b""):
        self.returncode, self.stdout, self.stderr = 0, stdout, b""


class FakePc:
    """The PC side of the pieces: one staging file, the checks the PC script makes, what finally ran."""

    def __init__(self, *, fail_round=None):
        self.staged = ""
        self.ran = None
        self.calls = []
        self.sizes = []
        self.fail_round = fail_round

    def runner(self, argv, **_kw):
        run = argv[argv.index("--run") + 1]
        self.sizes.append(len(run.encode("utf-8")) + 1)
        inner = _INNER.search(run).group("body")
        self.calls.append(inner)
        text = "ok\n"
        if "AppendAllText" in inner:
            offset = int(re.search(r"-ne (\d+)\)", inner).group(1))
            piece = re.search(r"AppendAllText\(\$p,'([A-Za-z0-9+/=]*)'", inner).group(1)
            if self.fail_round is not None and len(self.calls) == self.fail_round:
                text = "nothing\n"
            elif len(self.staged) != offset:
                text = staged.STAGE_ERROR + "offset\n"
            else:
                self.staged += piece
                text = staged.STAGE_OK + str(len(self.staged)) + "\n"
        elif "ComputeHash" in inner:
            total = int(re.search(r"Length -ne (\d+)\)", inner).group(1))
            digest = re.search(r"-ne '([0-9a-f]{64})'", inner).group(1)
            raw = base64.b64decode(self.staged)
            if len(self.staged) != total or hashlib.sha256(raw).hexdigest() != digest:
                text = staged.STAGE_ERROR + "digest\n"
            else:
                self.ran = raw.decode("utf-8")
                self.staged = ""
                text = "ran\n"
        elif "Remove-Item" in inner and "padiem-stage" in inner:
            self.staged = ""
            text = staged.STAGE_OK + "removed\n"
        else:
            self.ran = inner
        out = (ENVELOPE_PREFIX + base64.b64encode(text.encode()).decode() + "\n" + EXIT_SENTINEL + "0\n").encode()
        found = _TAG.search(run)
        if found:
            out = out.replace(ENVELOPE_PREFIX.encode(), (ENVELOPE_PREFIX + found.group(0) + ":").encode(), 1)
        return _Done(out)


def _port(pc):
    return MeshCentralCliCommandPort(
        command_runner=pc.runner, meshctrl_js="/opt/meshcentral/meshctrl.js",
        login_user="padiemadmin", password_provider=lambda: "x", url="wss://127.0.0.1:4443")


def _write_script(size_bytes: int) -> str:
    """A pc_write-shaped script: the content is Base64 inside a literal, with Korean text in it."""
    text = ("한글이 섞인 UTF-8 텍스트 줄입니다. abc 123 \"따옴표\" 'quote'\n" * (size_bytes // 60 + 1))
    text = text.encode("utf-8")[:size_bytes].decode("utf-8", "ignore")
    payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return "$payload = [Convert]::FromBase64String('" + payload + "'); 'PADIEM_PC_ACCOUNT=done'"


class StagedCommandTests(unittest.TestCase):
    def test_oversize_korean_writes_arrive_byte_for_byte(self):
        for size in (200_000, 500_000, 2_000_000):
            with self.subTest(size=size):
                command = _write_script(size)
                self.assertGreater(len(command.encode("utf-8")), _MAX_ARGV_ELEMENT_BYTES)
                pc = FakePc()
                outcome = _port(pc).run_command(node_ref=NODE, command=command, timeout_seconds=30,
                                                stage_oversize=True)
                self.assertEqual(outcome.termination, "exited")
                self.assertEqual(pc.ran.encode("utf-8"), command.rstrip(" \t\r\n").encode("utf-8"))
                self.assertLessEqual(max(pc.sizes), _MAX_ARGV_ELEMENT_BYTES)
                pieces, _ = staged.pieces(command.rstrip(" \t\r\n"))
                self.assertEqual(len(pc.calls), len(pieces) + 1)     # pieces, then the loader
                self.assertEqual(pc.staged, "")                       # nothing is left on the PC

    def test_forty_bytes_travel_as_before(self):
        pc = FakePc()
        outcome = _port(pc).run_command(node_ref=NODE, command="'가' * 3; Get-Date", timeout_seconds=30,
                                            stage_oversize=True)
        self.assertEqual(outcome.termination, "exited")
        self.assertEqual(len(pc.calls), 1)
        self.assertIn("Get-Date", pc.calls[0])
        self.assertNotIn("padiem-stage", pc.calls[0])

    def test_a_piece_the_pc_did_not_confirm_stops_before_anything_runs(self):
        pc = FakePc(fail_round=2)
        with self.assertRaises(MeshCentralCommandRefused) as caught:
            _port(pc).run_command(node_ref=NODE, command=_write_script(500_000), timeout_seconds=30,
                                  stage_oversize=True)
        self.assertEqual(caught.exception.stage_code, "stage_piece_unconfirmed")
        self.assertIsNone(pc.ran)                                     # the write never ran
        self.assertEqual(pc.staged, "")                               # and the pieces were removed
        body = staged.refusal_body(caught.exception)
        self.assertEqual(body, b"PADIEM_COMMAND_NOT_EXECUTED=stage_piece_unconfirmed\n")

    def test_other_refusals_keep_an_empty_body(self):
        self.assertEqual(staged.refusal_body(MeshCentralCommandRefused("x")), b"")

    def test_staging_is_off_unless_the_caller_asks(self):
        pc = FakePc()
        with self.assertRaises(MeshCentralCommandRefused):
            _port(pc).run_command(node_ref=NODE, command="x" * 200_000, timeout_seconds=30)
        self.assertEqual(pc.calls, [])

    def test_the_executor_lane_asks_for_it(self):
        from types import SimpleNamespace
        from kagent.pc_share_deadline import command_run_kwargs
        executor = SimpleNamespace(
            _command_port=_port(FakePc()), active_dispatch_ids=lambda: (), _line_guard=lambda d: None)
        dispatch = SimpleNamespace(node_ref=NODE, command_text="x", dispatch_id="dsp_" + "a" * 32)
        kwargs = command_run_kwargs(executor=executor, dispatch=dispatch, phase=lambda *_: None,
                                    deadline_kwargs={})
        self.assertIs(kwargs.get("stage_oversize"), True)
        old = SimpleNamespace(_command_port=SimpleNamespace(run_command=lambda **kw: None),
                              active_dispatch_ids=lambda: (), _line_guard=lambda d: None)
        self.assertNotIn("stage_oversize", command_run_kwargs(
            executor=old, dispatch=dispatch, phase=lambda *_: None, deadline_kwargs={}))


@unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell"), "needs Windows PowerShell")
class StagedScriptsRunInPowerShell(unittest.TestCase):
    """The PC-side text is real PowerShell: join, verify, run in the caller's scope."""

    def _ps(self, tmp: Path, script: str) -> str:
        path = tmp / "round.ps1"
        path.write_bytes(b"\xef\xbb\xbf" + ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + script).encode("utf-8"))
        done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)],
                              capture_output=True, timeout=120)
        return done.stdout.decode("utf-8", "replace")

    def test_pieces_join_and_run_with_korean_text(self):
        import tempfile
        command = "$v = '한글 가나다'; \"RESULT=\" + $v + \" \" + ('x' * 70000).Length"
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            parts, digest = staged.pieces(command)
            token = "ab12cd34ef56ab12"
            offset = 0
            for part in parts:
                self.assertIn(staged.STAGE_OK + str(offset + len(part)),
                              self._ps(tmp, staged.append_script(token, offset, part)))
                offset += len(part)
            self.assertIn(staged.STAGE_ERROR + "offset", self._ps(tmp, staged.append_script(token, 0, "AAAA")))
            out = self._ps(tmp, staged.loader_script(token, offset, digest))
            self.assertIn("RESULT=한글 가나다 70000", out)
            self.assertIn(staged.STAGE_OK + "removed", self._ps(tmp, staged.remove_script(token)))

    def test_a_wrong_digest_runs_nothing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            parts, digest = staged.pieces("'RAN'")
            token = "cd34ef56ab12cd34"
            self._ps(tmp, staged.append_script(token, 0, parts[0]))
            out = self._ps(tmp, staged.loader_script(token, len(parts[0]), "0" * 64))
            self.assertIn(staged.STAGE_ERROR + "digest", out)
            self.assertNotIn("RAN", out.replace(staged.STAGE_ERROR, ""))


if __name__ == "__main__":
    unittest.main()
