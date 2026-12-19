"""helper_env_apply.sh checks (#9942 step 2).

The Chat .env, the deploy lock and systemctl are all pointed at temp
fixtures; a local HTTP server answers the loopback health URL. Nothing
touches a real service or the production .env.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from deploy_harness import BASH_BIN, BASH_BIN_SKIP_REASON


SCRIPT = Path(__file__).resolve().parents[1] / "helper_env_apply.sh"
URL = "https://downloads.padiem.net/pc-helper/0.3.0-rc11/padiem-user-helper.exe"
NEW_VALUES = {
    "PC_USER_HELPER_INSTALL_URL": URL,
    "PC_USER_HELPER_SHA256": "a" * 64,
    "PC_USER_HELPER_PARSER_SHA256": "b" * 64,
    "PC_USER_HELPER_MANIFEST_SHA256": "c" * 64,
}
OLD_VALUES = {
    "PC_USER_HELPER_INSTALL_URL": "https://downloads.padiem.net/pc-helper/0.3.0-rc9/padiem-user-helper.exe",
    "PC_USER_HELPER_SHA256": "1" * 64,
    "PC_USER_HELPER_PARSER_SHA256": "2" * 64,
    "PC_USER_HELPER_MANIFEST_SHA256": "3" * 64,
}
ORIGINAL_LINES = [
    "# server env fixture",
    "OTHER_KEY=keep-me",
    "PC_USER_HELPER_INSTALL_URL=" + OLD_VALUES["PC_USER_HELPER_INSTALL_URL"],
    "PC_USER_HELPER_SHA256=" + OLD_VALUES["PC_USER_HELPER_SHA256"],
    "PC_USER_HELPER_PARSER_SHA256=" + OLD_VALUES["PC_USER_HELPER_PARSER_SHA256"],
    "PC_USER_HELPER_MANIFEST_SHA256=" + OLD_VALUES["PC_USER_HELPER_MANIFEST_SHA256"],
    "LAST_LINE=keep-last",
]


class _HealthHandler(BaseHTTPRequestHandler):
    ok = True

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        body = b'{"status": "ok"}' if self.ok else b'{"status": "down"}'
        self.send_response(200 if self.ok else 503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # quiet
        pass


def _have_flock() -> bool:
    return shutil.which("flock") is not None or _have_fcntl()


def _have_fcntl() -> bool:
    try:
        import fcntl  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipIf(BASH_BIN is None, BASH_BIN_SKIP_REASON)
@unittest.skipUnless(_have_flock(), "flock/fcntl required for the deploy lock")
class HelperEnvApplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.env_file = self.root / ".env"
        self.env_file.write_text("\n".join(ORIGINAL_LINES) + "\n", encoding="utf-8")
        self.lock_file = self.root / "deploy.lock"
        self.calls = self.root / "systemctl.calls"
        self.systemctl = self._make_stub("systemctl", 0)
        _HealthHandler.ok = True
        self.health = ThreadingHTTPServer(("127.0.0.1", 0), _HealthHandler)
        self.addCleanup(self.health.shutdown)
        threading.Thread(target=self.health.serve_forever, daemon=True).start()
        self.env = {
            **os.environ,
            "PADIEM_COM2_CHAT_ENV_FILE": self.env_file.as_posix(),
            "PADIEM_COM2_DEPLOY_LOCK": self.lock_file.as_posix(),
            "PADIEM_COM2_DEPLOY_LOCK_WAIT": "15",
            "PADIEM_COM2_SYSTEMCTL": self.systemctl.as_posix(),
            "PADIEM_COM2_CHAT_HEALTH_URL": (
                f"http://127.0.0.1:{self.health.server_address[1]}/health"
            ),
            "PADIEM_HELPER_ENV_HEALTH_ATTEMPTS": "5",
            "PADIEM_HELPER_ENV_HEALTH_INTERVAL": "1",
            "PADIEM_HELPER_ENV_ALLOW_NONROOT": "1",
        }

    def _make_stub(self, name: str, exit_code: int) -> Path:
        stub = self.root / name
        stub.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$*" >> "{self.calls.as_posix()}"\n'
            f"exit {exit_code}\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return stub

    def _run(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                BASH_BIN, SCRIPT.as_posix(),
                URL, NEW_VALUES["PC_USER_HELPER_SHA256"],
                NEW_VALUES["PC_USER_HELPER_PARSER_SHA256"],
                NEW_VALUES["PC_USER_HELPER_MANIFEST_SHA256"],
                *extra,
            ],
            capture_output=True, text=True, timeout=60, env=self.env,
        )

    def _lines(self) -> list[str]:
        return self.env_file.read_text(encoding="utf-8").splitlines()

    def _backups(self) -> list[Path]:
        return sorted(self.root.glob(".env.bak-helper-*"))

    def test_dry_run_prints_values_and_changes_nothing(self):
        result = self._run()
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("HELPER_ENV_MODE=DRY_RUN", out)
        self.assertIn("LOCK=ACQUIRED", out)
        for key, new in NEW_VALUES.items():
            self.assertIn(f"HELPER_ENV_KEY={key} CURRENT={OLD_VALUES[key]} NEW={new}", out)
        self.assertEqual(self._lines(), ORIGINAL_LINES)
        self.assertEqual(self._backups(), [])
        self.assertFalse(self.calls.exists())

    def test_apply_changes_only_the_four_keys(self):
        result = self._run("--apply")
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("HELPER_ENV_APPLIED=YES", out)
        expected = [
            "PC_USER_HELPER_INSTALL_URL=" + NEW_VALUES["PC_USER_HELPER_INSTALL_URL"],
            "PC_USER_HELPER_SHA256=" + NEW_VALUES["PC_USER_HELPER_SHA256"],
            "PC_USER_HELPER_PARSER_SHA256=" + NEW_VALUES["PC_USER_HELPER_PARSER_SHA256"],
            "PC_USER_HELPER_MANIFEST_SHA256=" + NEW_VALUES["PC_USER_HELPER_MANIFEST_SHA256"],
        ]
        after = self._lines()
        self.assertEqual(len(after), len(ORIGINAL_LINES))
        for before, now in zip(ORIGINAL_LINES, after):
            if any(before.startswith(key + "=") for key in NEW_VALUES):
                self.assertIn(now, expected)
            else:
                self.assertEqual(now, before)
        backups = self._backups()
        self.assertEqual(len(backups), 1)
        self.assertEqual(
            backups[0].read_text(encoding="utf-8").splitlines(), ORIGINAL_LINES
        )
        self.assertIn("restart padiem-chat-com2.service", self.calls.read_text())

    def test_restart_failure_rolls_back(self):
        self.systemctl = self._make_stub("systemctl-fail", 1)
        self.env["PADIEM_COM2_SYSTEMCTL"] = self.systemctl.as_posix()
        result = self._run("--apply")
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertIn("HELPER_ENV_ROLLBACK=YES", out)
        self.assertIn("REASON=RESTART_FAILED", out)
        self.assertEqual(self._lines(), ORIGINAL_LINES)
        self.assertEqual(len(self._backups()), 1)

    def test_apply_waits_for_the_deploy_lock(self):
        holder = self._hold_lock()
        timer = threading.Timer(2.0, holder)
        started = time.monotonic()
        timer.start()
        try:
            result = self._run("--apply")
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("HELPER_ENV_APPLIED=YES", out)
        self.assertGreaterEqual(elapsed, 1.5, out)

    def _hold_lock(self):
        if _have_fcntl():
            import fcntl

            handle = open(self.lock_file, "a+", encoding="utf-8")
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release() -> None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                handle.close()

            self.addCleanup(handle.close)
            return release
        holder = subprocess.Popen(
            [BASH_BIN, "-c", 'exec 9>>"$1"; flock 9; sleep 30', "bash",
             self.lock_file.as_posix()],
        )
        self.addCleanup(holder.kill)
        deadline = time.time() + 5
        while time.time() < deadline:
            probe = subprocess.run(
                [BASH_BIN, "-c", 'exec 9>>"$1"; flock -n 9', "bash",
                 self.lock_file.as_posix()],
                capture_output=True,
            )
            if probe.returncode != 0:
                break
            time.sleep(0.1)
        return holder.kill


if __name__ == "__main__":
    unittest.main()
