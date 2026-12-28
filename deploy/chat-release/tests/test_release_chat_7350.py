"""#7350 contracts: the release script owns its audit log, and the Cloudflare
account is resolved before the front-version lookup.

(가) $env:CLOUDFLARE_ACCOUNT_ID is set at script start — before
Get-FrontVersionIds can run. A multi-account stored wrangler login makes a
bare deployments-list call fail there, and a release without a rollback
point must stop before deploying; a dry-run only warns.
(나) the audit-log number is picked by the script: the highest release_*.log
number (.failed.log included) + 1, existing files are never overwritten, and
an explicit -LogPath that already exists is refused.
(다) an unfinished release log written in the last 10 minutes stops a real run
unless -Force; completed logs do not block; a dry-run only warns.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "release_chat.ps1"


def _powershell_exe():
    for name in ("pwsh", "powershell"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def _extract_functions():
    """The shipped log helpers, lifted verbatim out of the release
    script so the runtime tests exercise exactly what ships. The executable
    start block after them is excluded (it reads the caller's params), and
    the extraction starts at the first function — the marker's "(#7350)"
    tail would parse as an unclosed parenthesized comment."""
    text = SCRIPT.read_text(encoding="utf-8")
    body = text.split("function Get-ReleaseLogMaxNumber", 1)[1]
    body = "function Get-ReleaseLogMaxNumber" + body.split("$Script:LogDir = ", 1)[0]
    return body


def _run_driver(code):
    """Compose a driver script: the shipped helpers + the test calls.
    Returns (returncode, combined_output)."""
    with tempfile.TemporaryDirectory() as tmp:
        driver = Path(tmp) / "driver.ps1"
        driver.write_text(_extract_functions() + "\n" + code, encoding="utf-8")
        exe = _powershell_exe()
        script_arg = str(driver) if Path(exe).name.lower().startswith("powershell") else driver.as_posix()
        result = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", script_arg],
            capture_output=True, text=True, timeout=120,
        )
        return result.returncode, result.stdout + result.stderr


class ReleaseAccountAndLogStaticContract(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")

    def test_account_id_resolves_before_the_version_lookup(self):
        """(가) order: the start-of-script account-ID assignment must run
        before the first Get-FrontVersionIds call — a multi-account stored
        wrangler login fails a bare deployments-list call (release_32,
        2026-11-10). The definition position is irrelevant; the call site is
        what reads the account."""
        first = self.text.find("$env:CLOUDFLARE_ACCOUNT_ID = $Script:CloudflareAccountId")
        self.assertGreaterEqual(first, 0)
        call = self.text.find("$prevIds = @(Get-FrontVersionIds)")
        self.assertGreaterEqual(call, 0)
        self.assertLess(first, call)

    def test_unreadable_version_stops_before_deploy_dryrun_only_warns(self):
        """(가) a release without a rollback point refuses to deploy: the
        STEP3 stop sits before the wrangler deploy call, and the dry-run path
        only prints the unreadable-version warning."""
        stop_at = self.text.find("STEP3_FAIL: could not read the current front Version ID")
        deploy_at = self.text.find("deploy --keep-vars --assets $stampStaticDir")
        self.assertGreaterEqual(stop_at, 0)
        self.assertGreaterEqual(deploy_at, 0)
        self.assertLess(stop_at, deploy_at)
        self.assertIn("current front Version ID unreadable on this machine", self.text)

    def test_log_parameters_exist(self):
        """(나)(다) the runner no longer picks the number nor needs a blind
        retry past a concurrent release: -LogPath and -Force exist."""
        self.assertRegex(self.text, r"\[string\]\$LogPath = \"\"")
        self.assertRegex(self.text, r"\[switch\]\$Force")

    def test_transcript_opens_and_closes(self):
        """(나) the script writes its own audit log (a transcript mirroring
        the release output) and closes it on the completion path; the auto
        path never targets an existing file, so the transcript never
        overwrites one."""
        self.assertIn("Start-Transcript -Path $Script:ReleaseLogPath", self.text)
        self.assertIn("Stop-Transcript", self.text)
        self.assertNotIn("-Append", self.text)

    def test_auto_mode_never_returns_an_existing_file(self):
        """(나) auto numbering skips taken numbers (the 2026-11-10 same-number
        overwrite): the while loop bumps until the candidate is free."""
        resolve = self.text.split("function Resolve-ReleaseLogPath", 1)[1]
        resolve = resolve.split("\nfunction ", 1)[0]
        self.assertIn("$n = (Get-ReleaseLogMaxNumber $Dir) + 1", resolve)
        self.assertIn("while (Test-Path -LiteralPath $candidate)", resolve)

    def test_log_dir_exists_on_windows_and_linux_runners(self):
        """(나) the audit-log directory resolves on a Windows host (USERPROFILE)
        and on the Linux CI dry-run runners (HOME) — the PR #7351 first run
        died on a null Join-Path argument before any step could run."""
        block = self.text.split("$Script:LogDir = $env:USERPROFILE", 1)[1]
        block = block.split("$recentLogs = Get-RecentReleaseLogs", 1)[0]
        self.assertIn("$Script:LogDir = $env:HOME", block)
        self.assertIn("RELEASE_LOG_FAIL: no user profile directory", block)

    def test_guard_counts_only_real_and_failed_logs(self):
        """#7350 follow-up: the 10-minute guard must never see a dry-run log —
        the standard “dry-run first, then the real deploy” flow would stop
        every real run behind its own dry-run transcript and teach lanes to
        pass -Force."""
        guard = self.text.split("function Get-RecentReleaseLogs", 1)[1]
        guard = guard.split("\nfunction ", 1)[0]
        code_part = guard.split("$cutoff = (Get-Date)", 1)[1]
        self.assertIn("'^release_\\d+(\\.failed)?\\.log$'", code_part)
        self.assertNotIn(".dryrun", code_part)

    def test_number_sequence_includes_dryrun_and_failed(self):
        """The shared number sequence counts all three kinds, so a dry-run
        transcript never collides with the next real release number."""
        fn = self.text.split("function Get-ReleaseLogMaxNumber", 1)[1]
        fn = fn.split("\nfunction ", 1)[0]
        self.assertIn("(\\.dryrun|\\.failed)?", fn)

    def test_dryrun_flag_flows_into_the_log_path(self):
        """The start block tells Resolve-ReleaseLogPath whether this run is a
        dry-run; only then does the transcript carry the .dryrun marker."""
        self.assertIn("Resolve-ReleaseLogPath $LogPath $Script:LogDir -DryRun:$DryRun", self.text)

    def test_real_run_stops_on_a_recent_log_unless_forced(self):
        """(다) a release log written in the last 10 minutes stops a real run
        unless -Force; the dry-run branch only warns."""
        guard = self.text.split("$recentLogs = Get-RecentReleaseLogs", 1)[1]
        guard = guard.split("Start-Transcript", 1)[0]
        self.assertIn("RELEASE_LOG_FAIL", guard)
        self.assertIn("another release may be in progress", guard)
        self.assertIn("Pass -Force to release anyway", guard)
        self.assertIn("a real run stops here unless -Force (a dry-run only warns)", guard)


class ReleaseLogNumberRuntime(unittest.TestCase):
    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_number_picks_max_plus_one_from_a_mixed_list(self):
        """(나) release_31.failed.log + release_63.log mixed → next is 64; a
        non-numeric name (release_first.log) and foreign logs are ignored."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in ("release_31.failed.log", "release_63.log", "release_7.log",
                         "release_first.log", "chat_99.log"):
                (base / name).write_text("x", encoding="utf-8")
            code = (
                "$out = Resolve-ReleaseLogPath '' '" + str(base) + "'\n"
                "Write-Output ('RES=' + $out)\n"
            )
            rc, combined = _run_driver(code)
            self.assertEqual(rc, 0, combined)
            match = re.search(r"RES=(\S+)", combined)
            self.assertIsNotNone(match, combined)
            self.assertEqual(Path(match.group(1).strip()).name, "release_64.log")

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_explicit_existing_logpath_is_refused(self):
        """(나) an explicitly passed log path that already exists is refused —
        the audit log is never overwritten."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            existing = base / "release_55.log"
            existing.write_text("keep", encoding="utf-8")
            code = (
                "try { Resolve-ReleaseLogPath '" + str(existing) + "' '" + str(base) + "' | Out-Null; "
                "Write-Output 'NO_THROW' } catch { Write-Output ('THREW: ' + $_.Exception.Message) }\n"
            )
            rc, combined = _run_driver(code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("THREW", combined)
            self.assertNotIn("NO_THROW", combined)
            self.assertIn("never overwritten", combined)
            self.assertEqual(existing.read_text(encoding="utf-8"), "keep")

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_explicit_new_logpath_is_returned_as_is(self):
        """(나) an explicit path that does not exist is honored (the caller
        owns the name only until it collides with a real file)."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "release_named.log"
            code = (
                "$out = Resolve-ReleaseLogPath '" + str(target) + "' '" + str(base) + "'\n"
                "Write-Output ('RES=' + $out)\n"
            )
            rc, combined = _run_driver(code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("RES=" + str(target), combined)
            self.assertFalse(target.exists())

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_recent_log_window_counts_only_new_files(self):
        """(다) the 10-minute window sees a fresh release log (failed logs
        included) and stops seeing it once it ages past the window."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "release_77.log").write_text("x", encoding="utf-8")
            (base / "release_78.failed.log").write_text("x", encoding="utf-8")
            (base / "release_79.log").write_text("x", encoding="utf-8")
            code = (
                "$c1 = @(Get-RecentReleaseLogs '" + str(base) + "').Count; "
                "(Get-Item (Join-Path '" + str(base) + "' 'release_79.log')).LastWriteTime = (Get-Date).AddMinutes(-20); "
                "$c2 = @(Get-RecentReleaseLogs '" + str(base) + "').Count; "
                "Write-Output ('COUNTS=' + $c1 + ',' + $c2)\n"
            )
            rc, combined = _run_driver(code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("COUNTS=3,2", combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_guard_counts_real_and_failed_but_not_dryrun(self):
        """#7350 follow-up: a fresh dry-run log alone never trips the guard;
        fresh real-run and failed logs still do."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in ("release_80.dryrun.log", "release_81.log", "release_82.failed.log"):
                (base / name).write_text("x", encoding="utf-8")
            code = "Write-Output ('COUNTS=' + @(Get-RecentReleaseLogs '" + str(base) + "').Count)\n"
            rc, combined = _run_driver(code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("COUNTS=2", combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_recent_log_terminal_markers_and_guard(self):
        """Exercise shipped helpers against mock transcripts only, never deploy."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fixtures = {
                "release_1.log": "STEP 2/6 deploy\nstill working\n",
                "release_2.log": "STEP 1/6 pin\nSTEP1_FAIL: mock failure\n",
                "release_3.failed.log": "STEP 2/6 deploy\nException: STEP2_FAIL: mock failure\n",
                "release_4.log": "STEP 6/6 report\nRELEASE SUMMARY\n",
                "release_5.log": "  release complete; the summary below is the deploy record\n",
                "release_6.log": "Windows PowerShell transcript end\nEnd time: 20261124090000\n",
                "release_7.log": "Windows PowerShell \uAE30\uB85D \uB05D\n**********************\n",
                "release_8.log": "RELEASE_LOG_FAIL: mock failure\n",
                "release_9.log": "STEP 2/6 deploy\nnot a STEP2_FAIL: marker\n",
                "release_10.log": "STEP 6/6 report\nSTEP 1/6 pin\nstill working\n",
                "release_11.dryrun.log": "STEP 1/6 pin\n",
                "release_12.failed.log": "no terminal marker\n",
                "release_13.log": 'PS>TerminatingError(): "STEP3_FAIL: mock failure"\n',
                "release_14.log": "STEP 5/6 verify\n",
                "release_15.log": 'PS>TerminatingError(): "STEP4_FAIL: fixture"\n  rolling the front back to fixture\n',
                "release_16.log": 'PS>TerminatingError(): "STEP4_FAIL: fixture"\n  rolling the front back to fixture\nSTEP4_FAIL: fixture\n',
            }
            for name, content in fixtures.items():
                (base / name).write_text(content, encoding="utf-8")
            quoted = str(base).replace("'", "''")
            code = (
                f"$dir = '{quoted}'\n"
                "(Get-Item (Join-Path $dir 'release_14.log')).LastWriteTime = (Get-Date).AddMinutes(-20)\n"
                "$names = @(Get-RecentReleaseLogs $dir | ForEach-Object { $_.Name } | Sort-Object)\n"
                "Write-Output ('BLOCK=' + ($names -join ','))\n"
            )
            rc, combined = _run_driver(code)
            self.assertEqual(rc, 0, combined)
            self.assertIn(
                "BLOCK=release_1.log,release_10.log,release_12.failed.log,release_15.log,release_9.log",
                combined.splitlines(),
            )

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_real_guard_blocks_only_unfinished_and_keeps_force_and_dryrun(self):
        """Run the exact guard block without the transcript or deployment steps."""
        source = SCRIPT.read_text(encoding="utf-8")
        guard = "$recentLogs = Get-RecentReleaseLogs" + source.split(
            "$recentLogs = Get-RecentReleaseLogs", 1
        )[1].split("$Script:ReleaseLogPath = ", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            log = base / "release_1.log"
            log.write_text("STEP 2/6 deploy\n", encoding="utf-8")
            quoted = str(base).replace("'", "''")
            code = (
                f"$Script:LogDir = '{quoted}'\n"
                "function Write-Info($Text) { if ($Text -like 'WARNING:*') { 'WARN' } else { 'FORCED' } }\n"
                "function Check([bool]$DryRun, [bool]$Force) {\n"
                "    try {\n" + guard + "\n        'ALLOW'\n"
                "    } catch { if ($_.Exception.Message -like 'RELEASE_LOG_FAIL:*') { 'BLOCK' } else { throw } }\n"
                "}\n"
                "'active=' + ((Check $false $false) -join ',')\n"
                "'force=' + ((Check $false $true) -join ',')\n"
                "'dry=' + ((Check $true $false) -join ',')\n"
                "Set-Content (Join-Path $Script:LogDir 'release_1.log') 'STEP2_FAIL: fixture' -Encoding UTF8\n"
                "'failed=' + ((Check $false $false) -join ',')\n"
                "Set-Content (Join-Path $Script:LogDir 'release_1.log') 'STEP 6/6 report' -Encoding UTF8\n"
                "'success=' + ((Check $false $false) -join ',')\n"
            )
            rc, combined = _run_driver(code)
            self.assertEqual(rc, 0, combined)
            for expected in ("active=BLOCK", "force=FORCED,ALLOW", "dry=WARN,ALLOW",
                             "failed=ALLOW", "success=ALLOW"):
                self.assertIn(expected, combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_log_read_failure_keeps_guard_closed(self):
        code = (
            "function Get-Content { throw 'mock read failure' }\n"
            "Write-Output ('FINISHED=' + (Test-ReleaseLogFinished 'mock.log'))\n"
        )
        rc, combined = _run_driver(code)
        self.assertEqual(rc, 0, combined)
        self.assertIn("FINISHED=False", combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_dryrun_number_follows_the_shared_sequence(self):
        """65.dryrun + 64 → the next real release is 66.log and the next
        dry-run transcript is 66.dryrun.log (one shared sequence)."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in ("release_65.dryrun.log", "release_64.log"):
                (base / name).write_text("x", encoding="utf-8")
            code = (
                "$real = Resolve-ReleaseLogPath '' '" + str(base) + "'\n"
                "$dry = Resolve-ReleaseLogPath '' '" + str(base) + "' -DryRun\n"
                "Write-Output ('REAL=' + $real)\n"
                "Write-Output ('DRY=' + $dry)\n"
            )
            rc, combined = _run_driver(code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("REAL=" + str(base / "release_66.log"), combined)
            self.assertIn("DRY=" + str(base / "release_66.dryrun.log"), combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_dryrun_candidate_skips_taken_numbers(self):
        """A taken release_66.log and release_66.dryrun.log push the next
        dry-run transcript to 67 — an existing file is never overwritten."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in ("release_66.log", "release_66.dryrun.log"):
                (base / name).write_text("x", encoding="utf-8")
            code = (
                "$out = Resolve-ReleaseLogPath '' '" + str(base) + "' -DryRun\n"
                "Write-Output ('RES=' + $out)\n"
            )
            rc, combined = _run_driver(code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("RES=" + str(base / "release_67.dryrun.log"), combined)


if __name__ == "__main__":
    unittest.main()
