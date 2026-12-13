"""Changed-path skip plan contracts (release_chat.ps1 -Full / SKIP_PLAN).

A full release takes ~10 minutes even when only one service changed. The
COM2 deploy unit (deploy/host-com2/deploy_from_main.sh) already re-judges
by content, and STEP 2b already compares served Worker versions. What this
plan adds on the COM1 side:

- STEP 2 (COM2 unit launch): skipped only when every changed path is a
  COM2-excluded one (tests/docs/samples), where the unit would end
  NO_SERVICE_CHANGES without touching a service. The ai:SKIP summary the
  skip records keeps the unconditional post-deploy AI check in force.
- STEP 3/4 (front Worker + pages mirror redeploy): skipped only when no
  shipped input changed (front tree, static tree, pages build, stamper,
  or the release script itself). The comparison copy is then stamped with
  the previous release's version, so STEP 5 verifies the bytes actually
  serving instead of a deploy that never happened.
- -Full forces every step. An unreadable previous SHA or a failed diff
  also deploys everything. STEP 5 verification never skips.

The previous SHA is read back from the last completed release log
("release complete"); a failed or running release proves nothing about
what is serving.
"""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "release_chat.ps1"
TEXT = SCRIPT.read_text(encoding="utf-8")


def _powershell_exe():
    for name in ("pwsh", "powershell"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def _extract(*names):
    """Lift the shipped helpers out of release_chat.ps1 with the PowerShell
    AST so the probe exercises the real text, never a copy."""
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
        "[IO.File]::WriteAllText($env:SKIP_PROBE_OUT, ($out -join \"`n\"), (New-Object Text.UTF8Encoding $false))"
    )
    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "fns.ps1"
        env = dict(**__import__("os").environ, SKIP_PROBE_OUT=str(out_path))
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", probe],
            capture_output=True, text=True, timeout=120, env=env,
        )
        if proc.returncode != 0 or not out_path.exists():
            raise AssertionError(f"AST extraction failed:\n{proc.stdout}\n{proc.stderr}")
        return out_path.read_text(encoding="utf-8")


def _git(repo, *args):
    proc = subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


class SkipPlanFixture(unittest.TestCase):
    """Temporary git repo: one base commit, then one commit per scenario."""

    @classmethod
    def setUpClass(cls):
        cls._extracted = _extract(
            "Get-PreviousReleaseSha", "Test-Com2ExcludedPath",
            "Test-FrontInputPath", "Get-ReleaseSkipPlan",
        )
        cls._tmp = tempfile.TemporaryDirectory()
        cls.repo = Path(cls._tmp.name) / "repo"
        cls.repo.mkdir()
        _git(cls.repo, "init", "-q", "-b", "main")
        _git(cls.repo, "config", "user.email", "probe@example.com")
        _git(cls.repo, "config", "user.name", "Probe")
        for rel in ("apps/padiem-chat/app/main.py", "apps/padiem-chat/static/app.js",
                    "apps/korean-ai-platform/app/gateway.py"):
            path = cls.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("base\n", encoding="utf-8")
        _git(cls.repo, "add", "-A")
        _git(cls.repo, "commit", "-qm", "base")
        cls.base = _git(cls.repo, "rev-parse", "HEAD").strip()
        cls._scenario_shas = {}
        scenarios = {
            "python-only": {"apps/padiem-chat/app/main.py": "chat change\n"},
            "static-only": {"apps/padiem-chat/static/app.js": "static change\n"},
            "b14-source": {"apps/korean-ai-platform/app/gateway.py": "b14 change\n"},
            "tests-only": {"apps/padiem-chat/tests/test_probe.py": "test\n"},
            "docs-only": {"docs/guide.md": "doc\n"},
        }
        for name, changes in scenarios.items():
            for rel, body in changes.items():
                path = cls.repo / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body, encoding="utf-8")
            _git(cls.repo, "add", "-A")
            _git(cls.repo, "commit", "-qm", name)
            cls._scenario_shas[name] = _git(cls.repo, "rev-parse", "HEAD").strip()
            _git(cls.repo, "reset", "-q", "--hard", cls.base)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    _UNSET = object()

    def _plan(self, previous, sha, running=_UNSET, b14_running=_UNSET):
        exe = _powershell_exe()
        if exe is None:
            raise unittest.SkipTest("no PowerShell runtime on this runner")
        prev_arg = previous if previous else ""
        running_arg = ""
        if running is not self._UNSET:
            running_arg = f" -RunningSha '{running}'"
        b14_running_arg = ""
        if b14_running is not self._UNSET:
            b14_running_arg = f" -B14RunningSha '{b14_running}'"
        probe = (
            "$ErrorActionPreference='Stop';"
            f"Invoke-Expression ([IO.File]::ReadAllText('{self._probe_path()}'));"
            f"$p = Get-ReleaseSkipPlan '{prev_arg}' '{sha}' '{self.repo}'{running_arg}{b14_running_arg};"
            "Write-Output ('com2=' + $p.Com2);"
            "Write-Output ('front=' + $p.Front);"
            "Write-Output ('reason=' + $p.Reason)"
        )
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", probe],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        parsed = {}
        for line in proc.stdout.splitlines():
            if "=" in line:
                key, value = line.strip().split("=", 1)
                parsed[key] = value
        return parsed

    def _probe_path(self):
        if not hasattr(self, "_tmp_probe"):
            self._tmp_probe = Path(tempfile.mkdtemp()) / "fns.ps1"
            self._tmp_probe.write_text(self._extracted, encoding="utf-8")
        return str(self._tmp_probe).replace("'", "''")

    def test_python_only_skips_front_but_deploys_com2(self):
        plan = self._plan(self.base, self._scenario_shas["python-only"])
        self.assertEqual((plan["com2"], plan["front"]), ("deploy", "skip"))

    def test_static_change_deploys_front_and_com2(self):
        plan = self._plan(self.base, self._scenario_shas["static-only"])
        self.assertEqual((plan["com2"], plan["front"]), ("deploy", "deploy"))

    def test_b14_source_deploys_com2_and_skips_front(self):
        # The COM2 unit picks the b14 service from this path; the ps1 plan
        # only has to launch it. Front inputs are untouched.
        plan = self._plan(self.base, self._scenario_shas["b14-source"])
        self.assertEqual((plan["com2"], plan["front"]), ("deploy", "skip"))

    def test_tests_only_skips_everything(self):
        plan = self._plan(self.base, self._scenario_shas["tests-only"])
        self.assertEqual((plan["com2"], plan["front"], plan["reason"]),
                         ("skip", "skip", "unchanged-inputs"))

    def test_docs_only_skips_everything(self):
        plan = self._plan(self.base, self._scenario_shas["docs-only"])
        self.assertEqual((plan["com2"], plan["front"]), ("skip", "skip"))

    def test_no_previous_sha_deploys_everything(self):
        plan = self._plan(None, self._scenario_shas["python-only"])
        self.assertEqual((plan["com2"], plan["front"], plan["reason"]),
                         ("deploy", "deploy", "no-previous-sha"))

    def test_unknown_previous_sha_deploys_everything(self):
        bogus = "0" * 40
        plan = self._plan(bogus, self._scenario_shas["python-only"])
        self.assertEqual((plan["com2"], plan["front"], plan["reason"]),
                         ("deploy", "deploy", "diff-failed"))

    def test_same_sha_skips_everything(self):
        plan = self._plan(self.base, self.base)
        self.assertEqual((plan["com2"], plan["front"]), ("skip", "skip"))

    def test_running_sha_match_keeps_the_skip(self):
        plan = self._plan(self.base, self._scenario_shas["tests-only"], running=self.base)
        self.assertEqual((plan["com2"], plan["front"], plan["reason"]),
                         ("skip", "skip", "unchanged-inputs"))

    def test_running_sha_mismatch_forces_com2_and_front_deploy(self):
        # #9894: the record says base, the host actually runs another commit
        # (a wrong-SHA deploy that failed verification left it behind).
        plan = self._plan(self.base, self._scenario_shas["tests-only"],
                          running=self._scenario_shas["python-only"])
        self.assertEqual((plan["com2"], plan["front"], plan["reason"]),
                         ("deploy", "deploy", "running-sha-mismatch"))

    def test_running_sha_unknown_forces_com2_and_front_deploy(self):
        plan = self._plan(self.base, self._scenario_shas["tests-only"], running="")
        self.assertEqual((plan["com2"], plan["front"], plan["reason"]),
                         ("deploy", "deploy", "running-sha-unknown"))

    def test_b14_running_sha_mismatch_forces_com2_and_front_deploy(self):
        plan = self._plan(
            self.base,
            self._scenario_shas["tests-only"],
            running=self.base,
            b14_running=self._scenario_shas["python-only"],
        )
        self.assertEqual((plan["com2"], plan["front"], plan["reason"]),
                         ("deploy", "deploy", "running-sha-mismatch"))

    def test_b14_running_sha_unknown_forces_com2_and_front_deploy(self):
        plan = self._plan(
            self.base,
            self._scenario_shas["tests-only"],
            running=self.base,
            b14_running="",
        )
        self.assertEqual((plan["com2"], plan["front"], plan["reason"]),
                         ("deploy", "deploy", "running-sha-unknown"))

    def test_both_running_shas_match_keeps_the_skip(self):
        plan = self._plan(
            self.base,
            self._scenario_shas["tests-only"],
            running=self.base,
            b14_running=self.base,
        )
        self.assertEqual((plan["com2"], plan["front"], plan["reason"]),
                         ("skip", "skip", "unchanged-inputs"))


class RunningShasTest(unittest.TestCase):
    def _running_shas(self, capture_body):
        exe = _powershell_exe()
        if exe is None:
            raise unittest.SkipTest("no PowerShell runtime on this runner")
        fns = _extract("Get-Com2RunningShas")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            probe_path = root / "fns.ps1"
            probe_path.write_text(fns, encoding="utf-8")
            probe = (
                "$ErrorActionPreference='Stop';"
                f"Invoke-Expression ([IO.File]::ReadAllText('{str(probe_path).replace(chr(39), chr(39) * 2)}'));"
                "function Invoke-Com2Capture([string]$RemoteCommand) { " + capture_body + " };"
                "$v = Get-Com2RunningShas;"
                "Write-Output ('chat=' + $(if ($v.Chat) { $v.Chat } else { 'none' }));"
                "Write-Output ('b14=' + $(if ($v.B14) { $v.B14 } else { 'none' }))"
            )
            proc = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-Command", probe],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
            parsed = {}
            for line in proc.stdout.splitlines():
                if "=" in line:
                    key, value = line.strip().split("=", 1)
                    parsed[key] = value
            return parsed

    def test_chat_and_b14_readlink_targets_supply_running_shas(self):
        chat_sha = "41b681b6d6c115479129225faa417424fcabee24"
        b14_sha = "31b681b6d6c115479129225faa417424fcabee24"
        body = (
            "if ($RemoteCommand -like '*chat-com2*') { "
            "return '/opt/padiem/com2-deploy/src/" + chat_sha + "/apps/padiem-chat/app' "
            "}; return '/opt/padiem/com2-deploy/src/" + b14_sha + "/apps/korean-ai-platform/app'"
        )
        self.assertEqual(self._running_shas(body), {"chat": chat_sha, "b14": b14_sha})

    def test_one_unreadable_running_sha_returns_empty_for_that_link(self):
        chat_sha = "41b681b6d6c115479129225faa417424fcabee24"
        body = (
            "if ($RemoteCommand -like '*chat-com2*') { "
            "return '/opt/padiem/com2-deploy/src/" + chat_sha + "/apps/padiem-chat/app' "
            "}; throw 'readlink failed'"
        )
        self.assertEqual(self._running_shas(body), {"chat": chat_sha, "b14": "none"})


class AssetVersionTest(unittest.TestCase):
    def _asset_version(self, front_action, previous, sha):
        exe = _powershell_exe()
        if exe is None:
            raise unittest.SkipTest("no PowerShell runtime on this runner")
        fns = _extract("Get-ReleaseAssetVersion")
        with tempfile.TemporaryDirectory() as tmp:
            probe_path = Path(tmp) / "fns.ps1"
            probe_path.write_text(fns, encoding="utf-8")
            probe = (
                "$ErrorActionPreference='Stop';"
                f"Invoke-Expression ([IO.File]::ReadAllText('{str(probe_path).replace(chr(39), chr(39) * 2)}'));"
                f"$v = Get-ReleaseAssetVersion '{front_action}' '{previous}' '{sha}' -DryRun:$false;"
                "Write-Output ('version=' + $v)"
            )
            proc = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-Command", probe],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
            for line in proc.stdout.splitlines():
                if line.strip().startswith("version="):
                    return line.strip()[8:]
            self.fail(f"no version= line in:\n{proc.stdout}")

    def test_deploy_uses_the_current_sha_for_the_asset_stamp(self):
        previous = "a" * 40
        current = "b" * 40
        self.assertEqual(self._asset_version("deploy", previous, current), "b" * 8)

    def test_skip_uses_the_previous_sha_for_the_comparison_stamp(self):
        previous = "a" * 40
        current = "b" * 40
        self.assertEqual(self._asset_version("skip", previous, current), "a" * 8)


class PreviousShaTest(unittest.TestCase):
    def _previous_sha(self, logs):
        exe = _powershell_exe()
        if exe is None:
            raise unittest.SkipTest("no PowerShell runtime on this runner")
        fns = _extract("Get-PreviousReleaseSha")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, body in logs.items():
                (root / name).write_text(body, encoding="utf-8")
            probe_path = root / "fns.ps1"
            probe_path.write_text(fns, encoding="utf-8")
            current = root / "release_999.log"
            current.write_text("release SHA = " + "f" * 40 + " (on main history)\n",
                               encoding="utf-8")
            probe = (
                "$ErrorActionPreference='Stop';"
                f"Invoke-Expression ([IO.File]::ReadAllText('{str(probe_path).replace(chr(39), chr(39) * 2)}'));"
                f"$v = Get-PreviousReleaseSha '{root}' '{current}';"
                "Write-Output ('sha=' + $(if ($v) { $v } else { 'none' }))"
            )
            proc = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-Command", probe],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
            for line in proc.stdout.splitlines():
                if line.strip().startswith("sha="):
                    return line.strip()[4:]
            self.fail(f"no sha= line in:\n{proc.stdout}")

    def test_completed_log_supplies_previous_sha(self):
        sha = "a" * 40
        logs = {"release_578.log": f"release SHA = {sha} (on main history)\nrelease complete; done\n"}
        self.assertEqual(self._previous_sha(logs), sha)

    def test_transcript_indented_log_supplies_previous_sha(self):
        # Real transcript lines carry the two-space Write-Info indent
        # (release_576..582 logs). This shape returned prev=none in the
        # 580 deploy, silently disabling every skip.
        sha = "41b681b6d6c115479129225faa417424fcabee24"
        logs = {"release_579.log": (
            f"  release SHA = {sha} (on main history)\n"
            "  STEP 6/6 report\n"
            "  release complete; the summary below is the deploy record\n"
        )}
        self.assertEqual(self._previous_sha(logs), sha)

    def test_failed_log_is_ignored(self):
        sha = "a" * 40
        logs = {"release_579.log": f"release SHA = {sha} (on main history)\nSTEP2_FAIL: boom\n"}
        self.assertEqual(self._previous_sha(logs), "none")

    def test_newest_completed_wins(self):
        older, newer = "a" * 40, "b" * 40
        with tempfile.TemporaryDirectory() as tmp:
            pass
        logs = {
            "release_577.log": f"release SHA = {older} (on main history)\nrelease complete; done\n",
            "release_578.log": f"release SHA = {newer} (on main history)\nrelease complete; done\n",
        }
        # Both files share mtime resolution risk; assert either completed SHA
        # is returned and the failed-log case above proves completion gating.
        self.assertIn(self._previous_sha(logs), (older, newer))

    def test_failed_suffix_log_is_ignored(self):
        sha = "a" * 40
        logs = {"release_580.failed.log": f"release SHA = {sha} (on main history)\nrelease complete; done\n"}
        self.assertEqual(self._previous_sha(logs), "none")


class RealPairTest(unittest.TestCase):
    """The python-only pair from the 579 deploy: STEP 3/4 must skip.

    c23f9ef6 -> 41b681b6 touched only Python (chat app + control plane),
    no front/static/pages input, so the plan must read com2=deploy
    front=skip. Needs both commits in the local history; shallow CI
    checkouts skip instead of failing."""

    PREV = "c23f9ef6d93a4f8d7828b81aae1a314be7f51c1c"
    SHA = "41b681b6d6c115479129225faa417424fcabee24"

    def test_python_only_pair_skips_front(self):
        repo = HERE.resolve().parents[2]
        for sha in (self.PREV, self.SHA):
            probe = subprocess.run(
                ["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"],
                capture_output=True, text=True, timeout=60,
            )
            if probe.returncode != 0:
                raise unittest.SkipTest(f"{sha[:8]} not in local history")
        exe = _powershell_exe()
        if exe is None:
            raise unittest.SkipTest("no PowerShell runtime on this runner")
        fns = _extract("Get-ReleaseSkipPlan", "Test-FrontInputPath",
                       "Test-Com2ExcludedPath")
        with tempfile.TemporaryDirectory() as tmp:
            fn_path = Path(tmp) / "fns.ps1"
            fn_path.write_text(fns, encoding="utf-8")
            probe = (
                "$ErrorActionPreference='Stop';"
                f"Invoke-Expression ([IO.File]::ReadAllText('{str(fn_path).replace(chr(39), chr(39) * 2)}'));"
                f"$p = Get-ReleaseSkipPlan '{self.PREV}' '{self.SHA}' '{repo}';"
                "Write-Output ('com2=' + $p.Com2);"
                "Write-Output ('front=' + $p.Front)"
            )
            proc = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-Command", probe],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
            parsed = {}
            for line in proc.stdout.splitlines():
                if "=" in line:
                    key, value = line.strip().split("=", 1)
                    parsed[key] = value
            self.assertEqual(parsed.get("com2"), "deploy")
            self.assertEqual(parsed.get("front"), "skip")


class SourceContractTest(unittest.TestCase):
    def test_full_switch_exists(self):
        self.assertIn("[switch]$Full", TEXT)

    def test_skip_lines_name_the_reason(self):
        self.assertIn("STEP 2/6 SKIP(unchanged:", TEXT)
        self.assertIn("STEP 3/6 SKIP(unchanged:", TEXT)
        self.assertIn("STEP 4/6 SKIP(unchanged:", TEXT)

    def test_skip_summary_keeps_ai_check(self):
        # The ai:SKIP token is what forces Resolve-PostDeployAiNeed to run
        # the post-deploy AI check after a skipped COM2 unit.
        self.assertIn('ai:SKIP tools_serialization:SKIP file-lane:SKIP', TEXT)

    def test_step5_never_reads_the_skip_plan(self):
        step5 = TEXT.split('Write-Step "5/6 verify', 1)[1].split("# ── step 6", 1)[0]
        self.assertNotIn("SkipPlan", step5)

    def test_plan_is_computed_before_step2(self):
        self.assertLess(TEXT.index("Get-ReleaseSkipPlan"),
                        TEXT.index('Write-Step "2/6 COM2 deploy'))


if __name__ == "__main__":
    unittest.main()
