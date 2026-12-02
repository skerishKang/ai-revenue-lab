"""Ops issue 102: a download the official client gave up on names the client's own reason.

The executor journal (12-01..12-03) shows 16 of 32 two-step reads ending in
"the official meshcentral client wrote no staged read" and nothing else. The
MeshCentral relay log for the same instants shows why that line was all there
was: the client closed the file session about 0.3 s after it opened, before the
agent had started the transfer, and the client said so on its standard output
("Connection Closed.", "Download canceled.", a server result line). The port
threw that output away (stdout went to the null device) and kept only standard
error, which this client never writes to, so every failure read the same.

The port now keeps the tail of both streams and the client's exit code, and the
refusal carries them, without the credential or the relay cookies.
"""
from __future__ import annotations

import io
import os
import tempfile
import unittest
from types import SimpleNamespace

from kagent.local_agent_meshcentral_private_reader import (
    MeshCentralCliFileReadPort,
    MeshCentralDownloadFailed,
    MeshCentralReadRefused,
)

NODE_REF = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
FILE_PATH = "C:\\work\\big.txt"
PASSWORD = "s3cret-at-call-time"


class _Child:
    """One meshctrl download child: prints what the official client prints, then exits."""

    def __init__(self, *, stdout="", stderr="", returncode=0, write_target=None, target=None):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(stdout)
        self.stderr = io.StringIO(stderr)
        self.returncode = returncode
        self._polls = 0
        self._write, self._target = write_target, target

    def poll(self):
        self._polls += 1
        if self._polls < 2:
            return None
        if self._write is not None and self._target and not os.path.exists(self._target):
            with open(self._target, "wb") as handle:
                handle.write(self._write)
        return self.returncode

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass


class DownloadFailureReasonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.kwargs = {}

    def _port(self, **child):
        def popen(argv, **kwargs):
            self.kwargs = kwargs
            target = argv[argv.index("--target") + 1]
            return _Child(target=target, **child)

        return MeshCentralCliFileReadPort(
            command_runner=lambda argv, **kw: SimpleNamespace(returncode=0),
            meshctrl_js=r"C:\meshcentral-test\node_modules\meshcentral\meshctrl.js",
            login_user="padiemadmin", password_provider=lambda: PASSWORD,
            url="wss://127.0.0.1:4443", work_dir=self.temp.name, popen_factory=popen,
        )

    def _refusal(self, port):
        with self.assertRaises(MeshCentralReadRefused) as caught:
            port.read_bytes(node_ref=NODE_REF, file_path=FILE_PATH, timeout_seconds=30)
        return caught.exception

    def test_a_session_the_client_closed_early_names_its_exit_and_its_last_words(self):
        port = self._port(stdout="Connecting...\nWaiting for Agent...\nConnected.\nConnection Closed.\n")
        refusal = self._refusal(port)
        self.assertIsInstance(refusal, MeshCentralDownloadFailed)
        message = str(refusal)
        # The old words stay first: other readers match on them.
        self.assertTrue(message.startswith("the official meshcentral client wrote no staged read"), message)
        self.assertIn("exit 0", message)
        self.assertIn("Connection Closed.", message)
        self.assertEqual(os.listdir(self.temp.name), [])

    def test_the_reason_fits_the_executor_trace_line(self):
        long_noise = "Waiting for Agent... " * 20
        refusal = self._refusal(self._port(stdout=long_noise + "Download canceled.\n"))
        # The executor prints the class name and the first 160 characters of the message.
        traced = (type(refusal).__name__ + ":" + " ".join(str(refusal).split()))[:160 + len(type(refusal).__name__) + 1]
        self.assertIn("Download canceled.", traced)

    def test_the_client_output_is_read_while_it_runs(self):
        self._port(stdout="Connected.\n")
        port = self._port(stdout="Connected.\n")
        self._refusal(port)
        import subprocess
        self.assertEqual(self.kwargs.get("stdout"), subprocess.PIPE)

    def test_a_nonzero_exit_names_the_code_and_the_output(self):
        refusal = self._refusal(self._port(stdout="Unable to create file: x\n", returncode=4))
        message = str(refusal)
        self.assertIn("refused the private read", message)
        self.assertIn("exit 4", message)
        self.assertIn("Unable to create file", message)

    def test_the_credential_and_relay_cookies_never_reach_the_reason(self):
        printed = ("Error: Unexpected server response: 401 wss://127.0.0.1:4443/meshrelay.ashx?"
                   "browser=1&p=5&auth=COOKIE123&rauth=RCOOKIE456 " + PASSWORD + "\nConnection Closed.\n")
        message = str(self._refusal(self._port(stdout=printed)))
        for secret in ("COOKIE123", "RCOOKIE456", PASSWORD):
            self.assertNotIn(secret, message)
        self.assertIn("Connection Closed.", message)

    def test_a_completed_download_is_unchanged(self):
        port = self._port(stdout="Download started\nDownload completed, 5 bytes written.\n", write_target=b"hello")
        raw = port.read_bytes(node_ref=NODE_REF, file_path=FILE_PATH, timeout_seconds=30)
        self.assertEqual(raw, b"hello")
        self.assertEqual(os.listdir(self.temp.name), [])

    def test_the_runner_path_names_the_exit_and_output_too(self):
        port = MeshCentralCliFileReadPort(
            command_runner=lambda argv, **kw: SimpleNamespace(
                returncode=0, stdout="Connected.\nConnection Closed.\n", stderr=""),
            meshctrl_js=r"C:\meshcentral-test\node_modules\meshcentral\meshctrl.js",
            login_user="padiemadmin", password_provider=lambda: PASSWORD,
            url="wss://127.0.0.1:4443", work_dir=self.temp.name,
        )
        message = str(self._refusal(port))
        self.assertIn("wrote no staged read", message)
        self.assertIn("exit 0", message)
        self.assertIn("Connection Closed.", message)


if __name__ == "__main__":
    unittest.main()
