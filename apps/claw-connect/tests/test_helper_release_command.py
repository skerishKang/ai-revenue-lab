"""Behavioral tests for tools/helper_release.ps1 (#9942).

A local HTTP server stands in for the public download URL. Nothing is
published: every run here is the default dry-run against 127.0.0.1.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools" / "helper_release.ps1"
VERSION = "0.3.0-rc8"
HELPER = "padiem-user-helper.exe"
PARSER = "padiem-document-parser.exe"
MANIFEST = "pc-helper-manifest.json"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_bundle(bundle: Path) -> dict[str, str]:
    bundle.mkdir(parents=True, exist_ok=True)
    members = {HELPER: b"helper-bytes", PARSER: b"parser-bytes"}
    artifacts = []
    for name in (HELPER, PARSER):
        data = members[name]
        (bundle / name).write_bytes(data)
        artifacts.append(
            {"filename": name, "sha256": _sha(data), "size_bytes": len(data)}
        )
    (bundle / MANIFEST).write_text(
        json.dumps({"schema": 1, "version": VERSION, "artifacts": artifacts}),
        encoding="utf-8",
    )
    return {name: _sha((bundle / name).read_bytes()) for name in (HELPER, PARSER, MANIFEST)}


@unittest.skipUnless(
    sys.platform == "win32" and shutil.which("powershell"),
    "PowerShell behavioral test (Windows only)",
)
class HelperReleaseCommand(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.bundle = self.root / "bundle"
        self.hashes = _write_bundle(self.bundle)
        self.public = self.root / "public"
        self.public.mkdir()
        handler = partial(SimpleHTTPRequestHandler, directory=str(self.public))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(self.server.shutdown)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _run(self, *extra: str) -> subprocess.CompletedProcess:
        out_root = self.root / "out"
        return subprocess.run(
            [
                "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(SCRIPT),
                "-ArtifactDir", str(self.bundle),
                "-BaseUrl", self.base_url,
                "-OutRoot", str(out_root),
                *extra,
            ],
            capture_output=True, text=True, timeout=120,
        )

    def _serve(self, name: str, data: bytes) -> None:
        target = self.public / "pc-helper" / VERSION / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def test_dry_run_is_default_and_prints_env_values(self):
        result = self._run()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("HELPER_RELEASE_PUBLISHED=False", output)
        self.assertIn(f"HELPER_RELEASE_VERSION={VERSION}", output)
        self.assertIn(
            f"PC_USER_HELPER_INSTALL_URL={self.base_url}/pc-helper/{VERSION}/{HELPER}",
            output,
        )
        self.assertIn(f"PC_USER_HELPER_SHA256={self.hashes[HELPER]}", output)
        self.assertIn(f"PC_USER_HELPER_PARSER_SHA256={self.hashes[PARSER]}", output)
        self.assertIn(
            f"PC_USER_HELPER_MANIFEST_SHA256={self.hashes[MANIFEST]}", output
        )

    def test_receipt_digest_mismatch_stops(self):
        (self.bundle / HELPER).write_bytes(b"tampered-helper")
        result = self._run()
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("candidate_digest_mismatch", output)
        self.assertNotIn("PC_USER_HELPER_SHA256=", output)

    def test_different_bytes_at_version_path_stops(self):
        self._serve(HELPER, b"someone-elses-helper")
        result = self._run()
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("immutable_release_conflict", output)
        self.assertNotIn("PC_USER_HELPER_SHA256=", output)

    def test_identical_bytes_already_served_passes_dry_run(self):
        for name in (HELPER, PARSER, MANIFEST):
            self._serve(name, (self.bundle / name).read_bytes())
        result = self._run()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn(f"PC_USER_HELPER_SHA256={self.hashes[HELPER]}", output)


if __name__ == "__main__":
    unittest.main()
