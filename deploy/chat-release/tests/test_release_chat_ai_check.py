"""The post-deploy AI check is unconditional (release_70/71 hole).

release_70 ended ai:FAIL and the release_71 -Force rerun landed on the same
COM2 SHA: the deploy unit reported ai:SKIP and the release went green without
a single AI verdict. -Force exists to lift the 10-minute guard only — never
the AI check. These contracts pin:

- the STEP2 gate reads the summary and runs the check whenever the COM2 unit
  did not produce ai:PASS (skip or a summary without an ai token);
- -Force has no path into that gate;
- a failed check stops the release (STEP2_FAIL);
- the COM2 qa-smoke credentials travel into the check process environment and
  are never printed.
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


def _extract_function(name):
    text = SCRIPT.read_text(encoding="utf-8")
    body = text.split("function " + name, 1)[1]
    body = "function " + name + body.split("\nfunction ", 1)[0]
    # The executable start block follows some helpers and carries the guard's
    # own -Force strings; it is not part of any extracted function.
    return body.split("$Script:LogDir = ", 1)[0]


def _run_driver(code):
    """Compose a driver script: the shipped AI-check helpers + the test calls.
    Returns (returncode, combined_output)."""
    with tempfile.TemporaryDirectory() as tmp:
        driver = Path(tmp) / "driver.ps1"
        driver.write_text(code, encoding="utf-8")
        exe = _powershell_exe()
        script_arg = str(driver) if Path(exe).name.lower().startswith("powershell") else driver.as_posix()
        result = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", script_arg],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        return result.returncode, (result.stdout or "") + (result.stderr or "")


class AiCheckGateStaticContract(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")

    def test_step2_runs_the_check_when_the_unit_skipped_it(self):
        """The gate sits after the summary validation and drives the check from
        the ai:PASS verdict — a summary without one cannot pass silently."""
        gate_at = self.text.find("(Resolve-PostDeployAiNeed $summaryLine) -eq 'run-check'")
        self.assertGreaterEqual(gate_at, 0)
        call_at = self.text.find("Invoke-PostDeployAiCheck -ScriptPath $aiScript")
        self.assertGreaterEqual(call_at, 0)
        self.assertGreater(call_at, gate_at)
        # The summary validation precedes the gate (the ai:FAIL summary keeps
        # failing there first).
        validation_at = self.text.find("STEP2_FAIL: COM2 deploy did not end chat:PASS/SKIP without FAIL")
        self.assertLess(validation_at, gate_at)

    def test_force_never_reaches_the_ai_check_gate(self):
        """-Force lifts the 10-minute guard only. The AI-check gate and the
        check runner must not reference $Force at all."""
        gate = self.text[self.text.find("(Resolve-PostDeployAiNeed $summaryLine) -eq 'run-check'"):]
        gate = gate.split("Write-Step \"3/6", 1)[0]
        self.assertNotIn("$Force", gate)
        runner = _extract_function("Invoke-PostDeployAiCheck")
        self.assertNotIn("$Force", runner)

    def test_a_failed_check_stops_the_release(self):
        """ai:FAIL-code output (or a missing credential pair) throws
        STEP2_FAIL — never a green summary."""
        self.assertIn("STEP2_FAIL: post-deploy AI check did not pass", self.text)
        self.assertIn("STEP2_FAIL: the COM2 qa-smoke env does not carry the AI-check credentials", self.text)

    def test_degraded_is_present_but_not_a_failure(self):
        """11-24: STEP2 names DEGRADED in the log and summary, and neither the
        summary validation nor the verdict resolver turns it into a FAIL.
        The summary validation now lives in Assert-Com2DeploySummary, so the
        contract reads that function instead of the old inline block."""
        validator = _extract_function("Assert-Com2DeploySummary")
        self.assertNotIn("DEGRADED", validator)
        self.assertIn("COM2 AI check DEGRADED", self.text)
        self.assertIn("AI_CHECK=DEGRADED (COM2 unit)", self.text)
        self.assertIn("return 'DEGRADED'", self.text)
        self.assertIn("ai:(PASS|DEGRADED)", self.text)

    def test_credentials_travel_without_printing(self):
        """The loader reads COM2's qa-smoke.env, requires the QA pair, and
        prints nothing — the values go straight into env:."""
        loader = _extract_function("Get-Com2QaCredentials")
        self.assertIn("qa-smoke.env", loader)
        self.assertIn("QA_DEPLOY_USERNAME", loader)
        self.assertIn("QA_DEPLOY_PASSWORD", loader)
        for banned in ("Write-Host", "Write-Output", "Write-Info", "Write-Step", "echo"):
            self.assertNotIn(banned, loader)


class AiCheckRuntime(unittest.TestCase):
    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_quoted_qa_values_lose_their_shell_quotes(self):
        """qa-smoke.env quotes its values for the shell; the child process must
        receive the bare value or the login answers invalid_credentials
        (release_114/117: ai:FAIL qa_login_refused)."""
        # The env value is assembled at runtime: a literal PASSWORD='…' fixture
        # line reads as a hardcoded credential to secret scanners (GitGuardian
        # incident on the purpose-split PR), and this file ships none.
        code = (
            "$raw = @'\n"
            "QA_DEPLOY_USERNAME='qa-user'\n"
            "QA_DEPLOY_PASSWORD=" + chr(39) + "qa-pass" + chr(39) + "\n"
            "OTHER=plain\n"
            "'@\n"
            "function Invoke-Com2Capture { return $raw }\n"
            "$creds = Get-Com2QaCredentials\n"
            "Write-Output ('U=' + $creds['QA_DEPLOY_USERNAME'])\n"
            "Write-Output ('P=' + $creds['QA_DEPLOY_PASSWORD'])\n"
            "Write-Output ('O=' + $creds['OTHER'])\n"
        )
        rc, combined = _run_driver(_extract_functions_block() + code)
        self.assertEqual(rc, 0, combined)
        self.assertIn("U=qa-user", combined)
        self.assertIn("P=qa-pass", combined)
        self.assertIn("O=plain", combined)
        self.assertNotIn("U='qa-user'", combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_resolve_post_deploy_ai_need(self):
        code = (
            "Write-Output ('A=' + (Resolve-PostDeployAiNeed 'chat:PASS p01:PASS b14:PASS queue:SKIP executor:SKIP ai:PASS'))\n"
            "Write-Output ('B=' + (Resolve-PostDeployAiNeed 'chat:SKIP p01:PASS b14:SKIP queue:SKIP executor:SKIP ai:SKIP'))\n"
            "Write-Output ('C=' + (Resolve-PostDeployAiNeed 'chat:SKIP p01:SKIP b14:SKIP queue:SKIP executor:SKIP'))\n"
            "Write-Output ('D=' + (Resolve-PostDeployAiNeed 'chat:PASS p01:SKIP b14:SKIP queue:SKIP executor:SKIP ai:DEGRADED error_code=upstream_timeout'))\n"
        )
        rc, combined = _run_driver(_extract_functions_block() + code)
        self.assertEqual(rc, 0, combined)
        self.assertIn("A=already-verified", combined)
        self.assertIn("B=run-check", combined)
        self.assertIn("C=run-check", combined)
        self.assertIn("D=already-verified", combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_the_check_passes_on_ai_pass_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "check.py"
            stub.write_text("print('ai:PASS')\n", encoding="utf-8")
            code = (
                "Invoke-PostDeployAiCheck -ScriptPath '" + str(stub) + "' -BaseUrl 'https://chat.padiem.net' "
                "-CredentialLoader { return @{} }\n"
                "Write-Output 'AI_CHECK_DONE'\n"
            )
            rc, combined = _run_driver(_extract_functions_block() + code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("post-deploy AI check = PASS", combined)
            self.assertIn("AI_CHECK_DONE", combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_the_check_accepts_degraded_output_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "check.py"
            stub.write_text("print('ai:DEGRADED error_code=upstream_timeout')\n", encoding="utf-8")
            code = (
                "function Write-Info([string]$Text) { Write-Host $Text }\n"
                "$r = Invoke-PostDeployAiCheck -ScriptPath '" + str(stub) + "' -BaseUrl 'https://chat.padiem.net' "
                "-CredentialLoader { return @{} }\n"
                "Write-Output ('RESULT=' + $r)\n"
            )
            rc, combined = _run_driver(_extract_functions_block() + code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("RESULT=DEGRADED", combined)
            self.assertIn("post-deploy AI check = DEGRADED error_code=upstream_timeout", combined)
            self.assertNotIn("STEP2_FAIL", combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_a_code_free_degraded_line_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "check.py"
            stub.write_text("print('ai:DEGRADED')\n", encoding="utf-8")
            code = (
                "try { Invoke-PostDeployAiCheck -ScriptPath '" + str(stub) + "' -BaseUrl 'https://chat.padiem.net' "
                "-CredentialLoader { return @{} } | Out-Null; Write-Output 'NO_THROW' }\n"
                "catch { Write-Output ('THREW: ' + $_.Exception.Message) }\n"
            )
            rc, combined = _run_driver(_extract_functions_block() + code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("THREW: STEP2_FAIL: post-deploy AI check did not pass", combined)
            self.assertNotIn("NO_THROW", combined)

    @unittest.skipIf(_powershell_exe() is None, "no PowerShell runtime on this runner")
    def test_the_check_fails_closed_on_ai_fail_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "check.py"
            stub.write_text("print('ai:FAIL empty_answer')\n", encoding="utf-8")
            code = (
                "try { Invoke-PostDeployAiCheck -ScriptPath '" + str(stub) + "' -BaseUrl 'https://chat.padiem.net' "
                "-CredentialLoader { return @{} } | Out-Null; Write-Output 'NO_THROW' }\n"
                "catch { Write-Output ('THREW: ' + $_.Exception.Message) }\n"
            )
            rc, combined = _run_driver(_extract_functions_block() + code)
            self.assertEqual(rc, 0, combined)
            self.assertIn("THREW: STEP2_FAIL: post-deploy AI check did not pass", combined)
            self.assertIn("ai:FAIL empty_answer", combined)
            self.assertNotIn("NO_THROW", combined)


def _extract_functions_block():
    """The shipped AI-check helpers, lifted verbatim so the runtime tests run
    exactly what ships. The executable start block after them is excluded —
    it reads the caller's params and its 10-minute guard would fire on the
    runner's own release logs."""
    text = SCRIPT.read_text(encoding="utf-8")
    body = text.split("function Invoke-Com2Capture", 1)[1]
    body = "function Invoke-Com2Capture" + body.split("$Script:LogDir = ", 1)[0]
    return body


if __name__ == "__main__":
    unittest.main()
