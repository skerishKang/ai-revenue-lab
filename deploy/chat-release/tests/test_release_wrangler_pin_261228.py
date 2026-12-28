"""The Chat release tool resolves pinned Wrangler once, then runs its JS directly.

npx prepares the pinned package and reports PATH; the tool validates the found
package.json name/version, then calls `node <wrangler.js>` for every probe,
deploy, and rollback. Fake scripts cover matching, mismatch, startup failure,
timeout, spaces/Korean paths, single npx use, and rollback command shape.
"""

from pathlib import Path
import json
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


def _write_fake_wrangler_package(root: Path, version: str, mode: str = "ok",
                                 printed_version: str | None = None) -> tuple[Path, Path]:
    package_dir = root / "node_modules" / "wrangler"
    bin_dir = package_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "package.json").write_text(json.dumps({
        "name": "wrangler", "version": version, "bin": {"wrangler": "bin/wrangler.js"},
    }), encoding="utf-8")
    printed = printed_version or version
    script = bin_dir / "wrangler.js"
    script.write_text(
        "const fs = require('fs');\n"
        "const args = process.argv.slice(2);\n"
        "if (process.env.FAKE_WRANGLER_LOG) fs.appendFileSync(process.env.FAKE_WRANGLER_LOG, args.join(' ') + '\\n');\n"
        f"const mode = {mode!r};\n"
        "if (mode === 'timeout') { setTimeout(() => {}, 10000); }\n"
        "else if (mode === 'broken') { console.error('TOKEN=secret https://example.invalid'); process.exit(7); }\n"
        "else if (args.includes('--version')) { console.log('wrangler ' + " + repr(printed) + "); }\n"
        "else { console.log(JSON.stringify({ok: true, args})); }\n",
        encoding="utf-8",
    )
    bin_link_dir = root / "node_modules" / ".bin"
    bin_link_dir.mkdir(parents=True, exist_ok=True)
    return script, bin_link_dir


def _write_fake_npx(directory: Path, log: Path | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    js = directory / "fake_npx.js"
    js.write_text(
        "const fs = require('fs');\n"
        "const args = process.argv.slice(2);\n"
        "if (process.env.FAKE_NPX_LOG) fs.appendFileSync(process.env.FAKE_NPX_LOG, args.join(' ') + '\\n');\n"
        "const mode = process.env.FAKE_NPX_MODE || 'ok';\n"
        "if (mode === 'broken') { console.error('TOKEN=secret https://example.invalid'); process.exit(7); }\n"
        "if (mode === 'timeout') { setTimeout(() => {}, 10000); }\n"
        "else { console.log(process.env.FAKE_NPX_PATH || ''); }\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        wrapper = directory / "fake_npx.cmd"
        wrapper.write_text('@echo off\r\nnode "%~dp0fake_npx.js" %*\r\n', encoding="ascii")
    else:
        wrapper = directory / "fake_npx"
        wrapper.write_text('#!/bin/sh\nexec node "$(dirname "$0")/fake_npx.js" "$@"\n', encoding="ascii")
        wrapper.chmod(0o755)
    return wrapper


class PinnedWranglerStaticContract(unittest.TestCase):
    def setUp(self):
        self.script = SCRIPT.read_text(encoding="utf-8")
        self.workers = WORKERS.read_text(encoding="utf-8")

    def test_version_number_lives_only_in_the_version_file(self):
        version = VERSION_FILE.read_text(encoding="utf-8").strip()
        self.assertEqual(version, "4.129.0")
        self.assertNotIn(version, self.script)
        self.assertNotIn(version, self.workers)

    def test_no_npx_cache_folder_name_is_encoded(self):
        self.assertNotIn("_npx", self.script)
        self.assertNotIn("_npx", self.workers)
        self.assertNotIn("shutil.which(\"wrangler", self.workers)

    def test_npx_is_only_used_for_resolution_and_entry_is_shared(self):
        self.assertIn("Resolve-WranglerEntry", self.script)
        self.assertIn("--wrangler-entry", self.script)
        self.assertIn("--wrangler-entry", self.workers)
        self.assertNotIn("& $Script:Npx", self.script)
        self.assertNotIn("npxRunner --yes", self.script)

    def test_preflight_runs_before_step_one(self):
        resolve = self.script.find("Resolve-WranglerEntry -NpxRunner $Script:Npx")
        preflight = self.script.find("Assert-WranglerPreflight -NodeRunner")
        step1 = self.script.find('Write-Step "1/6 ')
        self.assertGreaterEqual(resolve, 0)
        self.assertGreaterEqual(preflight, 0)
        self.assertGreater(step1, 0)
        self.assertLess(resolve, preflight)
        self.assertLess(preflight, step1)

    def test_failure_messages_are_distinct_and_timeout_is_separate(self):
        for text in (self.script, self.workers):
            self.assertIn("WRANGLER_START_FAIL: wrangler가 켜지지 않음", text)
            self.assertIn("WRANGLER_TIMEOUT: wrangler가 제한 시간 안에 답하지 않음", text)
            self.assertIn("WRANGLER_VERSION_FAIL: wrangler 판이 다름", text)
        self.assertIn("Version ID를 못 읽음", self.script)

    def test_rollback_command_uses_direct_node_and_entry(self):
        self.assertIn('`"{0}`" `"{1}`" rollback {2} --message release-step-failure --yes', self.script)

    def test_redirected_capture_starts_reading_on_every_os(self):
        fn = self.script.split("function Invoke-BoundedCapture", 1)[1].split("\nfunction ", 1)[0]
        self.assertNotIn("$useRedirect -and $isWindowsHost", fn)
        self.assertIn("if ($useRedirect) {\n            $outTask", fn)
        self.assertIn("$errTask = $process.StandardError.ReadToEndAsync()", fn)


class PythonDirectWranglerTests(unittest.TestCase):
    def _setup(self, root: Path, package_version="4.129.0", mode="ok", printed=None):
        package_root = root / "bin folder 한글" / "cache"
        entry, bin_dir = _write_fake_wrangler_package(
            package_root, package_version, mode=mode, printed_version=printed)
        npx = _write_fake_npx(root / "fake npx")
        log = root / "npx-calls.log"
        env = {
            "FAKE_NPX_PATH": str(bin_dir),
            "FAKE_NPX_LOG": str(log),
        }
        return entry, npx, log, env

    def test_resolve_and_verify_use_npx_once_then_node_from_temp_korean_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entry, npx, log, env = self._setup(root)
            temp_cwd = root / "temp call 빈칸"
            temp_cwd.mkdir()
            with mock.patch.dict(os.environ, env):
                resolved = release.resolve_wrangler_entry(str(npx), "4.129.0", cwd=temp_cwd)
                self.assertEqual(resolved.resolve(), entry.resolve())
                self.assertEqual(release.verify_wrangler(resolved, "4.129.0", cwd=temp_cwd), "4.129.0")
                rel = release.Release(root, str(npx), temp_cwd, "a" * 40, wrangler_entry=resolved)
                self.assertEqual(rel.wrangler, ["node", str(resolved.resolve())])
            self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 1)

    def test_resolve_rejects_mismatched_package_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, npx, _, env = self._setup(root, package_version="4.177.0")
            with mock.patch.dict(os.environ, env):
                with self.assertRaises(release.ReleaseError) as caught:
                    release.resolve_wrangler_entry(str(npx), "4.129.0", cwd=root)
            self.assertIn("wrangler 판이 다름", str(caught.exception))
            self.assertNotIn("4.177.0", str(caught.exception))

    def test_preflight_rejects_printed_version_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, npx, _, env = self._setup(root, printed="4.177.0")
            with mock.patch.dict(os.environ, env):
                entry = release.resolve_wrangler_entry(str(npx), "4.129.0", cwd=root)
            with self.assertRaises(release.ReleaseError) as caught:
                release.verify_wrangler(entry, "4.129.0", cwd=root)
            self.assertIn("wrangler 판이 다름", str(caught.exception))

    def test_preflight_rejects_startup_failure_without_raw_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entry, npx, _, env = self._setup(root, mode="broken")
            with mock.patch.dict(os.environ, env):
                resolved = release.resolve_wrangler_entry(str(npx), "4.129.0", cwd=root)
            with self.assertRaises(release.ReleaseError) as caught:
                release.verify_wrangler(resolved, "4.129.0", cwd=root)
            self.assertIn("wrangler가 켜지지 않음", str(caught.exception))
            self.assertNotIn("TOKEN", str(caught.exception))

    def test_preflight_timeout_has_its_own_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entry, npx, _, env = self._setup(root, mode="timeout")
            with mock.patch.dict(os.environ, env):
                resolved = release.resolve_wrangler_entry(str(npx), "4.129.0", cwd=root)
            with self.assertRaises(release.ReleaseError) as caught:
                release.verify_wrangler(resolved, "4.129.0", cwd=root, timeout=1)
            message = str(caught.exception)
            self.assertIn("wrangler가 제한 시간 안에 답하지 않음", message)
            self.assertNotIn("wrangler가 켜지지 않음", message)

    def test_home_installed_wrangler_is_not_called(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, npx, log, env = self._setup(root)
            home = root / "home"
            home_bin = home / "npm"
            home_bin.mkdir(parents=True)
            marker = root / "home-wrangler-called"
            if os.name == "nt":
                (home_bin / "wrangler.cmd").write_text(
                    f"@echo off\r\necho called > \"{marker}\"\r\necho 4.177.0\r\n", encoding="ascii")
            else:
                f = home_bin / "wrangler"
                f.write_text(f"#!/bin/sh\necho called > '{marker}'\necho 4.177.0\n", encoding="ascii")
                f.chmod(0o755)
            env["PATH"] = str(home_bin) + os.pathsep + os.environ.get("PATH", "")
            with mock.patch.dict(os.environ, env):
                resolved = release.resolve_wrangler_entry(str(npx), "4.129.0", cwd=root)
                release.verify_wrangler(resolved, "4.129.0", cwd=root)
            self.assertFalse(marker.exists())
            self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 1)


class PowerShellDirectWranglerTests(unittest.TestCase):
    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_resolve_once_preflight_matrix_and_korean_space_paths(self):
        exe = _powershell_exe()
        functions = _extract_functions(
            "Invoke-BoundedCapture", "Find-WranglerEntry", "Resolve-WranglerEntry",
            "Assert-WranglerResolution", "Test-WranglerPreflight", "Assert-WranglerPreflight",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package_root = root / "빈 칸 폴더" / "cache"
            entry_ok, bin_dir = _write_fake_wrangler_package(package_root, "4.129.0")
            wrong_print, _ = _write_fake_wrangler_package(
                root / "wrong print", "4.129.0", printed_version="4.177.0")
            broken, _ = _write_fake_wrangler_package(root / "broken", "4.129.0", mode="broken")
            slow, _ = _write_fake_wrangler_package(root / "slow", "4.129.0", mode="timeout")
            wrong_pkg_root = root / "wrong pkg"
            _write_fake_wrangler_package(wrong_pkg_root, "4.177.0")
            wrong_pkg_bin = wrong_pkg_root / "node_modules" / ".bin"
            npx = _write_fake_npx(root / "fake npx")
            npx_log = root / "npx.log"
            call_dir = root / "temp 작업 빈칸"
            call_dir.mkdir()
            def q(path):
                return str(path).replace("'", "''")
            body = "\n".join([
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8",
                functions,
                "function Write-Info($Text) { Write-Output ('INFO=' + $Text) }",
                "$version = '4.129.0'",
                f"$env:FAKE_NPX_LOG = '{q(npx_log)}'",
                f"$env:FAKE_NPX_PATH = '{q(bin_dir)}'",
                f"$res = Resolve-WranglerEntry -NpxRunner '{q(npx)}' -WranglerVersion $version -Directory '{q(call_dir)}'",
                "Write-Output ('RESOLVE=' + $res.State)",
                f"$entry = Assert-WranglerResolution $res $version",
                "Write-Output ('ENTRY_MATCH=' + ([IO.Path]::GetFullPath($entry) -eq [IO.Path]::GetFullPath('" + q(entry_ok) + "')))",
                f"$state = Test-WranglerPreflight -NodeRunner 'node' -WranglerEntry $entry -WranglerVersion $version -Directory '{q(call_dir)}'",
                "Write-Output ('PREFLIGHT=' + $state)",
                "try { Assert-WranglerPreflight -NodeRunner 'node' -WranglerEntry $entry -WranglerVersion $version -Directory '" + q(call_dir) + "'; Write-Output 'ASSERT_OK=1' } catch { Write-Output ('ASSERT_OK=ERR:' + $_.Exception.Message) }",
                f"foreach ($case in @(@('mismatch', '{q(wrong_print)}'), @('broken', '{q(broken)}'))) {{",
                "  $st = Test-WranglerPreflight -NodeRunner 'node' -WranglerEntry $case[1] -WranglerVersion $version -Directory '" + q(call_dir) + "'",
                "  Write-Output ('STATE=' + $case[0] + ':' + $st)",
                "}",
                f"$slowState = Test-WranglerPreflight -NodeRunner 'node' -WranglerEntry '{q(slow)}' -WranglerVersion $version -Directory '{q(call_dir)}' -TimeoutSeconds 1",
                "Write-Output ('STATE=timeout:' + $slowState)",
                f"$env:FAKE_NPX_PATH = '{q(wrong_pkg_bin)}'",
                f"$wrongRes = Resolve-WranglerEntry -NpxRunner '{q(npx)}' -WranglerVersion $version -Directory '{q(call_dir)}'",
                "Write-Output ('RESOLVE_WRONG=' + $wrongRes.State)",
                "Write-Output ('NPX_CALLS=' + @(Get-Content -LiteralPath $env:FAKE_NPX_LOG).Count)",
            ])
            probe = root / "probe.ps1"
            probe.write_text(body, encoding="utf-8-sig")
            result = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(probe)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = result.stdout
        self.assertIn("RESOLVE=ok", out)
        self.assertIn("ENTRY_MATCH=True", out)
        self.assertIn("PREFLIGHT=ok", out)
        self.assertIn("ASSERT_OK=1", out)
        self.assertIn("STATE=mismatch:version_mismatch", out)
        self.assertIn("STATE=broken:start_failed", out)
        self.assertIn("STATE=timeout:timeout", out)
        self.assertIn("RESOLVE_WRONG=version_mismatch", out)
        self.assertIn("NPX_CALLS=2", out)
        self.assertNotIn("TOKEN", out)
        self.assertNotIn("example.invalid", out)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_bounded_capture_returns_stdout_text(self):
        exe = _powershell_exe()
        functions = _extract_functions("Invoke-BoundedCapture")
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe.ps1"
            code = "\n".join([
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8",
                functions,
                "$r = Invoke-BoundedCapture -FilePath 'node' -Arguments @('-e', \"process.stdout.write('OUT') ; process.stderr.write('ERR')\")",
                "Write-Output ('CAPTURED=' + $r.Output)",
            ])
            probe.write_text(code, encoding="utf-8-sig")
            result = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(probe)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("CAPTURED=OUT", result.stdout)
        self.assertNotIn("CAPTURED=ERR", result.stdout)

if __name__ == "__main__":
    unittest.main()
