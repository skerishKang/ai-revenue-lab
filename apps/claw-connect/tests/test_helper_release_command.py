"""Behavioral tests for tools/helper_release.ps1 (#9942, step 2 bucket check).

-R2ObjectDir mirrors the release bucket locally, so the bucket-direct
existence check runs without network or credentials. Nothing is published:
every run here is the default dry-run.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools" / "helper_release.ps1"
VERSION = "0.3.0-rc16"
HELPER = "padiem-user-helper.exe"
PARSER = "padiem-document-parser.exe"
MANIFEST = "pc-helper-manifest.json"
# PowerShell prints its own error text in the console code page (cp949 on a Korean Windows),
# so the bytes are read as UTF-8 with replacement. The ASCII markers these tests look for
# survive in any locale, and a stray byte can no longer kill the reader thread.
TEXT_KWARGS = {"capture_output": True, "text": True, "encoding": "utf-8",
               "errors": "replace", "timeout": 120}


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
        self.bucket = self.root / "bucket"
        self.bucket.mkdir()

    def _run(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(SCRIPT),
                "-ArtifactDir", str(self.bundle),
                "-R2ObjectDir", str(self.bucket),
                "-OutRoot", str(self.root / "out"),
                *extra,
            ],
            **TEXT_KWARGS,
        )

    def _store(self, name: str, data: bytes) -> None:
        target = self.bucket / "pc-helper" / VERSION / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def test_dry_run_does_not_require_get_file_hash(self):
        wrapper = self.root / "without-hash-cmdlet.ps1"
        wrapper.write_text(
            "param([string]$ScriptPath)\n"
            "Set-Alias -Name Get-FileHash -Value Write-Error -Scope Global -Option AllScope -Force\n"
            "& $ScriptPath @args\n"
            "if (-not $?) { exit 1 }\n",
            encoding="ascii",
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(wrapper),
             str(SCRIPT), "-ArtifactDir", str(self.bundle), "-R2ObjectDir", str(self.bucket),
             "-OutRoot", str(self.root / "out")],
            **TEXT_KWARGS,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"PC_USER_HELPER_SHA256={self.hashes[HELPER]}", result.stdout)

    def test_dry_run_is_default_and_prints_env_values(self):
        result = self._run()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("HELPER_RELEASE_PUBLISHED=False", output)
        self.assertIn(f"HELPER_RELEASE_VERSION={VERSION}", output)
        self.assertIn(
            f"PC_USER_HELPER_INSTALL_URL=https://downloads.padiem.net"
            f"/pc-helper/{VERSION}/{HELPER}",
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

    def test_different_bytes_in_bucket_stops(self):
        self._store(HELPER, b"someone-elses-helper")
        result = self._run()
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("immutable_release_conflict", output)
        self.assertNotIn("PC_USER_HELPER_SHA256=", output)

    def test_identical_bytes_in_bucket_passes_dry_run(self):
        for name in (HELPER, PARSER, MANIFEST):
            self._store(name, (self.bundle / name).read_bytes())
        result = self._run()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn(f"PC_USER_HELPER_SHA256={self.hashes[HELPER]}", output)


class HelperReleaseTransportContract(unittest.TestCase):
    """-ApplyEnv reaches COM2's Linux shell and the public wait is the library default.

    COM2's ssh lands in a Windows shell without sudo, so the apply half must
    go through `wsl -u root -- bash -s` with the script on stdin. The public wait
    (36 checks, 5 s apart) comes from the publish library alone, and a 404 that
    outlasts the wait is a visibility delay, not a digest or upload failure.
    """

    def test_apply_env_uses_the_com2_wsl_root_shell_over_stdin(self):
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("'wsl','-u','root','--','bash','-s','--'", script)
        self.assertNotIn("'sudo','-n'", script)
        self.assertIn("-RedirectStandardInput $stdinFile", script)

    def test_public_wait_follows_the_library_default_and_a_lagging_404_is_named_apart(self):
        script = SCRIPT.read_text(encoding="utf-8")
        publish = (
            ROOT / "apps" / "claw-connect" / "release-windows-paired-publish.ps1"
        ).read_text(encoding="utf-8")
        # No private count here: the publish library's default (36) is the one wait.
        self.assertNotIn("PairedServedRetryLimit", script)
        self.assertRegex(publish, r"(?m)^\$script:PairedServedRetryLimit=36$")
        self.assertIn("helper_release_public_url_delayed", script)
        self.assertIn(
            "-like 'paired_served_uploaded_but_not_visible:*'", script
        )
        self.assertIn("paired_served_digest_mismatch", publish)


if __name__ == "__main__":
    unittest.main()
