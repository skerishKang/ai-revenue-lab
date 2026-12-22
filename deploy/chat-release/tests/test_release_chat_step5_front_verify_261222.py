"""STEP 5 public-host index.html verification contracts (release 680).

Release 680 deployed the new front Worker version at 21:06:50 and the STEP 5
check read https://chat.padiem.net/index.html about a second later. The
outgoing Worker answered with the previous ?v= page, the hash differed and the
step failed at once, rolling the front back even though the new version was
healthy a moment later.

The fix mirrors the pages alias rule that already handles the same switch
window:

- the public host index is re-checked ONLY while an older, non-empty ?v= stamp
  answers, with the Pages alias attempt count and interval (no new numbers);
- a page with the release's own ?v= but other bytes, a page mixing stamps, a
  missing stamp or a failed fetch fails at once and rolls the front back;
- exhausting the re-checks still fails and rolls back, and the verify line and
  the failure both carry the attempt count.
"""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "release_chat.ps1"

VERSION = "ab12cd34"
PINNED = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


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
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        raise AssertionError(f"could not extract {names}: {result.stdout}{result.stderr}")
    return result.stdout


def _run_ps(exe, body):
    probe_file = Path(tempfile.mkdtemp(prefix="front-verify-")) / "probe.ps1"
    try:
        probe_file.write_text(body, encoding="ascii")
        result = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(probe_file)],
            capture_output=True, text=True, timeout=300,
        )
    finally:
        shutil.rmtree(probe_file.parent, ignore_errors=True)
    if result.returncode != 0:
        raise AssertionError(f"probe failed (exit {result.returncode}): {result.stdout}{result.stderr}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


class FrontIndexRetryDecision(unittest.TestCase):
    """Only an older ?v= page is awaited and read again."""

    def _run_cases(self):
        exe = _powershell_exe()
        if exe is None:
            self.skipTest("no PowerShell runtime on this runner")
        functions = _extract_functions(
            "Test-PagesAliasRetryNeeded", "Invoke-FrontIndexVerify")

        def case(name, setup, probe_body, pinned=PINNED, version=VERSION):
            return (
                f"{setup}\n"
                "$probe = { " + probe_body + " }\n"
                f"$r = Invoke-FrontIndexVerify -Pinned '{pinned}' -Version '{version}' -Probe $probe\n"
                "Write-Output (\"CASE=" + name +
                ";Matched={0};Attempts={1};Failure={2}\" -f $r.Matched, $r.Attempts, $r.Failure)\n"
            )

        def seq(items):
            return (
                "$script:seq = @(" + ",".join(items) + ");\n$script:idx = 0\n"
            )

        def take():
            return "$p = $script:seq[$script:idx]; $script:idx = $script:idx + 1; $p"

        old_page = "[pscustomobject]@{Fetched=$true;Hash='old';Stamp='aaaaaaaa';Mixed=$false}"
        new_page = f"[pscustomobject]@{{Fetched=$true;Hash='{PINNED}';Stamp='{VERSION}';Mixed=$false}}"
        stale_then_wrong = (
            "[pscustomobject]@{Fetched=$true;Hash='old';Stamp='aaaaaaaa';Mixed=$false},"
            f"[pscustomobject]@{{Fetched=$true;Hash='other';Stamp='{VERSION}';Mixed=$false}}"
        )
        body = "\n".join([
            functions,
            "$Script:PagesAliasAttempts = 6\n",
            "$Script:PagesAliasRetrySeconds = 0\n",
            case("stale_then_fresh", seq([old_page, new_page]), take()),
            case("stale_then_wrong", seq([stale_then_wrong]), take()),
            case("permanent_stale", "", old_page),
            case("same_version_other_bytes", "",
                 f"[pscustomobject]@{{Fetched=$true;Hash='other';Stamp='{VERSION}';Mixed=$false}}"),
            case("no_stamp", "",
                 "[pscustomobject]@{Fetched=$true;Hash='other';Stamp='';Mixed=$false}"),
            case("mixed_stamp", "",
                 "[pscustomobject]@{Fetched=$true;Hash='old';Stamp='aaaaaaaa';Mixed=$true}"),
            case("mixed_stamp_new_version", "",
                 f"[pscustomobject]@{{Fetched=$true;Hash='other';Stamp='{VERSION}';Mixed=$true}}"),
            case("fetch_error", "",
                 "[pscustomobject]@{Fetched=$false;Hash='';Stamp='';Mixed=$false}"),
        ])
        lines = _run_ps(exe, body)
        cases = {}
        for line in lines:
            if not line.startswith("CASE="):
                continue
            fields = dict(part.split("=", 1) for part in line.split(";"))
            cases[fields["CASE"]] = fields
        return cases

    def test_an_older_page_is_read_again_and_matches(self):
        cases = self._run_cases()
        self.assertEqual(cases["stale_then_fresh"]["Matched"], "True")
        self.assertEqual(cases["stale_then_fresh"]["Attempts"], "2")
        self.assertEqual(cases["stale_then_fresh"]["Failure"], "")

    def test_a_real_mismatch_fails_on_the_first_attempt(self):
        cases = self._run_cases()
        # Same release stamp, other bytes: the upload is wrong, not late.
        self.assertEqual(cases["same_version_other_bytes"]["Matched"], "False")
        self.assertEqual(cases["same_version_other_bytes"]["Attempts"], "1")
        self.assertEqual(cases["same_version_other_bytes"]["Failure"], "mismatch")
        # No stamp at all: nothing proves the host is mid-switch.
        self.assertEqual(cases["no_stamp"]["Matched"], "False")
        self.assertEqual(cases["no_stamp"]["Attempts"], "1")
        self.assertEqual(cases["no_stamp"]["Failure"], "mismatch")
        # An error response is never retried.
        self.assertEqual(cases["fetch_error"]["Matched"], "False")
        self.assertEqual(cases["fetch_error"]["Attempts"], "1")
        self.assertEqual(cases["fetch_error"]["Failure"], "fetch_error")

    def test_a_mixed_stamp_page_fails_at_once(self):
        cases = self._run_cases()
        for name in ("mixed_stamp", "mixed_stamp_new_version"):
            with self.subTest(case=name):
                self.assertEqual(cases[name]["Matched"], "False")
                self.assertEqual(cases[name]["Attempts"], "1")
                self.assertEqual(cases[name]["Failure"], "mixed_stamp")

    def test_a_stale_first_attempt_then_a_real_mismatch_fails_without_exhausting(self):
        cases = self._run_cases()
        self.assertEqual(cases["stale_then_wrong"]["Matched"], "False")
        self.assertEqual(cases["stale_then_wrong"]["Attempts"], "2")
        self.assertEqual(cases["stale_then_wrong"]["Failure"], "mismatch")

    def test_exhaustion_keeps_failing(self):
        cases = self._run_cases()
        self.assertEqual(cases["permanent_stale"]["Matched"], "False")
        self.assertEqual(cases["permanent_stale"]["Attempts"], "6")
        self.assertEqual(cases["permanent_stale"]["Failure"], "retry_exhausted")


class StampVersions(unittest.TestCase):
    def test_distinct_stamps_are_collected(self):
        exe = _powershell_exe()
        if exe is None:
            self.skipTest("no PowerShell runtime on this runner")
        functions = _extract_functions("Get-HtmlStampVersions")
        body = "\n".join([
            functions,
            "$one = Get-HtmlStampVersions '<script src=\"a.js?v=aaaaaaaa\"></script><link href=\"b.css?v=aaaaaaaa\">'",
            "$mixed = Get-HtmlStampVersions '<script src=\"a.js?v=aaaaaaaa\"></script><link href=\"b.css?v=bbbbbbbb\">'",
            "$none = @(Get-HtmlStampVersions '<p>no stamps</p>')",
            "Write-Output ('ONE=' + (@($one) -join ','))",
            "Write-Output ('MIXED_COUNT=' + (@($mixed).Count))",
            "Write-Output ('NONE_COUNT=' + $none.Count)",
        ])
        lines = _run_ps(exe, body)
        self.assertIn("ONE=aaaaaaaa", lines)
        self.assertIn("MIXED_COUNT=2", lines)
        self.assertIn("NONE_COUNT=0", lines)


class Step5Wiring(unittest.TestCase):
    def test_front_index_uses_the_bounded_recheck_and_records_attempts(self):
        text = SCRIPT.read_text(encoding="utf-8")
        # The two numbers are the Pages alias ones; nothing new is introduced.
        self.assertIn("$Script:PagesAliasAttempts = 6", text)
        self.assertIn("$Script:PagesAliasRetrySeconds = 5", text)
        start = text.index("function Invoke-FrontIndexVerify")
        end = text.index("function Use-WranglerLoginForReadOnlyApi")
        fn = text[start:end]
        self.assertIn("$Script:PagesAliasAttempts", fn)
        self.assertIn("$Script:PagesAliasRetrySeconds", fn)
        self.assertIn("Test-PagesAliasRetryNeeded", fn)
        # STEP 5 front check calls it for index.html and records the attempts.
        step5 = text.split("5/6 verify the release surfaces", 1)[1].split("6/6 report", 1)[0]
        self.assertIn("Invoke-FrontIndexVerify -Pinned $pinned -Version $assetVersion", step5)
        self.assertIn("attempts=$($frontIndex.Attempts)", step5)
        self.assertIn("($($frontIndex.Failure) after $($frontIndex.Attempts) attempt(s))", step5)
        self.assertIn("if (-not $ok) {", step5)
        # The front plan line names the re-check in the dry run.
        self.assertIn("front index re-check: only while an older ?v= answers", text)


class LauncherRunsTheReleasedScript(unittest.TestCase):
    """The launcher must run the deploy script of the commit being released.

    The ops working tree is still on the previous release when the launcher
    runs (the deploy script moves that checkout to the target SHA inside its
    own run, and reads its own HEAD as the previous release), so running the
    worktree copy always runs the previous release's script.
    """

    def test_launcher_extracts_the_script_from_the_released_commit(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('git -C "$OPS" show "$SHA:deploy/host-com2/deploy_from_main.sh" > "$SCRIPT"', text)
        self.assertIn("bash $SCRIPT $SHA --apply --ops-checkout $OPS", text)
        self.assertIn("rm -f -- $SCRIPT", text)
        self.assertNotIn("bash $OPS/deploy/host-com2/deploy_from_main.sh", text)


if __name__ == "__main__":
    unittest.main()
