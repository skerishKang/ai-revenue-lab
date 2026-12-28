"""The Chat release tool uses one pinned Wrangler version from any folder.

The release must not resolve whatever wrangler is installed under the user
profile or on PATH. Before any deployment it checks that the pinned wrangler
starts and reports the exact pinned version, with distinct failures for a
startup failure, a version mismatch, and an unreadable front Version ID.
All runtime probes use fake npx/wrangler scripts and never call Cloudflare.
"""

from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
DIR = HERE.parent
SCRIPT = DIR / "release_chat.ps1"
WORKERS = DIR / "release_workers.py"
VERSION_FILE = DIR / "wrangler-version.txt"
sys.path.insert(0, str(DIR))
import release_workers as release


def _powershell_exe():
    for name in ("pwsh", "powershell"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def _extract_functions(*names):
    exe = _powershell_exe()
    if exe is None:
        raise unittest.SkipTest("no PowerShell runtime on this runner")
    wanted = "','".join(names)
    path_for_probe = str(SCRIPT).replace("'", "''")
    probe = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "$t=$null;$e=$null;"
        f"$ast=[System.Management.Automation.Language.Parser]::ParseFile('{path_for_probe}',[ref]$t,[ref]$e);"
        "$out=@();"
        f"foreach ($n in @('{wanted}')) {{"
        "  $fn=$ast.Find({param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq $n},$true);"
        "  if (-not $fn) { Write-Output ('MISSING=' + $n); exit 3 }"
        "  $out += $fn.Extent.Text"
        "};"
        "$out -join \"`n\""
    )
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", probe],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode != 0:
        raise AssertionError(f"could not extract {names}: {result.stdout}{result.stderr}")
    return result.stdout


def _write_fake_npx(directory: Path, mode: str, version: str, log: Path | None = None) -> Path:
    if os.name == "nt":
        wrapper = directory / "fake_npx.cmd"
        lines = ["@echo off"]
        if log is not None:
            lines.append(f'echo %* [cwd=%CD%]>>"{log}"')
        if mode == "broken":
            lines.append("echo TOKEN=secret https://example.invalid 1>&2")
            lines.append("exit /b 7")
        elif mode == "wrong":
            lines.append("echo wrangler 4.177.0")
        else:
            lines.append(f"echo wrangler {version}")
        wrapper.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")
    else:
        wrapper = directory / "fake_npx"
        lines = ["#!/bin/sh"]
        if log is not None:
            lines.append(f'echo "$* [cwd=$PWD]" >> "{log}"')
        if mode == "broken":
            lines.append("echo 'TOKEN=secret https://example.invalid' >&2")
            lines.append("exit 7")
        elif mode == "wrong":
            lines.append("echo 'wrangler 4.177.0'")
        else:
            lines.append(f"echo 'wrangler {version}'")
        wrapper.write_text("\n".join(lines) + "\n", encoding="ascii")
        wrapper.chmod(0o755)
    return wrapper


class PinnedWranglerStaticContract(unittest.TestCase):
    def setUp(self):
        self.script = SCRIPT.read_text(encoding="utf-8")
        self.workers = WORKERS.read_text(encoding="utf-8")

    def test_version_number_lives_only_in_the_version_file(self):
        version = VERSION_FILE.read_text(encoding="utf-8").strip()
        self.assertRegex(version, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertEqual(version, "4.129.0")
        self.assertNotIn(version, self.script)
        self.assertNotIn(version, self.workers)

    def test_both_tools_read_the_single_version_file_and_never_use_installed_wrangler(self):
        self.assertIn('wrangler-version.txt', self.script)
        self.assertIn('wrangler-version.txt', self.workers)
        self.assertNotIn('shutil.which("wrangler', self.workers)
        self.assertNotIn('$Script:Npx wrangler', self.script)
        self.assertNotIn('& $Script:Npx wrangler', self.script)

    def test_preflight_runs_before_step_one_and_before_any_wrangler_call(self):
        preflight = self.script.find("Assert-WranglerPreflight -NpxRunner $Script:Npx")
        step1 = self.script.find('Write-Step "1/6 ')
        self.assertGreaterEqual(preflight, 0)
        self.assertGreater(step1, 0)
        self.assertLess(preflight, step1)
        self.assertLess(preflight, self.script.find('Write-Step "2b/6 '))
        self.assertLess(preflight, self.script.find('Write-Step "3/6 '))

    def test_failure_messages_are_distinct_and_do_not_echo_wrangler_output(self):
        self.assertIn("WRANGLER_START_FAIL: wrangler가 켜지지 않음", self.script)
        self.assertIn("WRANGLER_VERSION_FAIL: wrangler 판이 다름", self.script)
        self.assertIn("Version ID를 못 읽음", self.script)
        self.assertIn("WRANGLER_START_FAIL: wrangler가 켜지지 않음", self.workers)
        self.assertIn("WRANGLER_VERSION_FAIL: wrangler 판이 다름", self.workers)


class PythonWranglerPinTests(unittest.TestCase):
    def test_release_uses_only_the_pinned_package_spec(self):
        rel = release.Release(Path("."), "npx", Path("."), "a" * 40)
        self.assertEqual(rel.wrangler, ["npx", "--yes", "wrangler@4.129.0"])

    def test_verify_wrangler_accepts_matching_version_from_a_temp_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            temp_cwd = root / "temp-call-folder"
            temp_cwd.mkdir()
            log = root / "calls.log"
            npx = _write_fake_npx(root, "ok", "4.129.0", log)
            self.assertEqual(release.verify_wrangler(str(npx), "4.129.0", cwd=temp_cwd), "4.129.0")
            calls = log.read_text(encoding="utf-8")
            self.assertIn("--yes wrangler@4.129.0 --version", calls)
            self.assertIn("cwd=", calls)
            self.assertIn(temp_cwd.name, calls)

    def test_verify_wrangler_rejects_a_different_version_without_raw_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            npx = _write_fake_npx(root, "wrong", "4.129.0")
            with self.assertRaises(release.ReleaseError) as caught:
                release.verify_wrangler(str(npx), "4.129.0", cwd=root)
            self.assertIn("wrangler 판이 다름", str(caught.exception))
            self.assertNotIn("4.177.0", str(caught.exception))

    def test_verify_wrangler_rejects_startup_failure_without_raw_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            npx = _write_fake_npx(root, "broken", "4.129.0")
            with self.assertRaises(release.ReleaseError) as caught:
                release.verify_wrangler(str(npx), "4.129.0", cwd=root)
            self.assertIn("wrangler가 켜지지 않음", str(caught.exception))
            self.assertNotIn("TOKEN", str(caught.exception))
            self.assertNotIn("example.invalid", str(caught.exception))

    def test_verify_wrangler_ignores_a_different_wrangler_installed_in_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home_bin = home / "AppData" / "Roaming" / "npm"
            home_bin.mkdir(parents=True)
            marker = root / "home-wrangler-called"
            if os.name == "nt":
                home_wrangler = home_bin / "wrangler.cmd"
                home_wrangler.write_text(f"@echo off\r\necho called > \"{marker}\"\r\necho 4.177.0\r\n",
                                         encoding="ascii")
            else:
                home_wrangler = home_bin / "wrangler"
                home_wrangler.write_text(f"#!/bin/sh\necho called > '{marker}'\necho 4.177.0\n",
                                         encoding="ascii")
                home_wrangler.chmod(0o755)
            npx = _write_fake_npx(root, "home", "4.129.0")
            with mock.patch.dict(os.environ, {
                "HOME": str(home), "USERPROFILE": str(home),
                "PATH": str(home_bin) + os.pathsep + os.environ.get("PATH", ""),
            }):
                self.assertEqual(release.verify_wrangler(str(npx), "4.129.0", cwd=root), "4.129.0")
            self.assertFalse(marker.exists(), "the home-installed wrangler must not be called")


class PowerShellWranglerPreflightTests(unittest.TestCase):
    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_preflight_matrix_and_distinct_failure_messages(self):
        exe = _powershell_exe()
        functions = _extract_functions(
            "Get-PinnedWranglerVersion", "Test-WranglerPreflight", "Assert-WranglerPreflight"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            call_dir = root / "call-from-here"
            call_dir.mkdir()
            ok_dir = root / "ok"; ok_dir.mkdir()
            wrong_dir = root / "wrong"; wrong_dir.mkdir()
            broken_dir = root / "broken"; broken_dir.mkdir()
            ok_npx = _write_fake_npx(ok_dir, "ok", "4.129.0")
            wrong_npx = _write_fake_npx(wrong_dir, "wrong", "4.129.0")
            broken_npx = _write_fake_npx(broken_dir, "broken", "4.129.0")
            body = "\n".join([
                functions,
                "function Write-Info($Text) { Write-Output ('INFO=' + $Text) }",
                "$version = Get-PinnedWranglerVersion '" + str(VERSION_FILE).replace("'", "''") + "'",
                "Write-Output ('VERSION=' + $version)",
                "foreach ($case in @(",
                "  @('ok', '" + str(ok_npx).replace("'", "''") + "'),",
                "  @('wrong', '" + str(wrong_npx).replace("'", "''") + "'),",
                "  @('broken', '" + str(broken_npx).replace("'", "''") + "')",
                ")) {",
                "  $state = Test-WranglerPreflight -NpxRunner $case[1] -WranglerVersion $version -Directory '" + str(call_dir).replace("'", "''") + "'",
                "  Write-Output ('STATE=' + $case[0] + ':' + $state)",
                "  try { Assert-WranglerPreflight -NpxRunner $case[1] -WranglerVersion $version -Directory '" + str(call_dir).replace("'", "''") + "'; Write-Output ('ASSERT=' + $case[0] + ':OK') }",
                "  catch { Write-Output ('ASSERT=' + $case[0] + ':' + $_.Exception.Message) }",
                "}",
            ])
            probe = root / "probe.ps1"
            probe.write_text(body, encoding="utf-8-sig")
            result = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(probe)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = result.stdout
        self.assertIn("VERSION=4.129.0", out)
        self.assertIn("STATE=ok:ok", out)
        self.assertIn("STATE=wrong:version_mismatch", out)
        self.assertIn("STATE=broken:start_failed", out)
        self.assertIn("ASSERT=ok:OK", out)
        self.assertIn("ASSERT=wrong:WRANGLER_VERSION_FAIL:", out)
        self.assertIn("ASSERT=broken:WRANGLER_START_FAIL:", out)
        self.assertNotEqual(
            out.split("ASSERT=wrong:", 1)[1].splitlines()[0],
            out.split("ASSERT=broken:", 1)[1].splitlines()[0],
        )
        self.assertNotIn("TOKEN", out)
        self.assertNotIn("example.invalid", out)


if __name__ == "__main__":
    unittest.main()
