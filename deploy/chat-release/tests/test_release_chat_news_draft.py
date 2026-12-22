"""배포 스크립트의 새 소식 후보 단계 계약.

(가) 성공한 실제 배포의 마지막(검증 통과 뒤)에서만 후보 스크립트를 부르고,
     만든 파일 경로를 출력한다.
(나) 후보 스크립트가 없거나 실패해도 배포 종료 코드는 바뀌지 않는다 — 경고
     한 줄만 남기고 계속한다.
(다) 게시(운영 DB 쓰기)는 부르지 않는다.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "release_chat.ps1"


def _powershell_exe() -> str | None:
    for name in ("pwsh", "powershell"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def _function(text: str, name: str) -> str:
    start = text.index(f"function {name}")
    body = text[start:]
    end = body.index("\n}\n") + 3
    return body[:end]


# The step falls back to the Windows user-scope variable. A machine that really
# has it set would leak its own folder into these tests, so the driver replaces
# that one lookup with the value the test names (unset by default).
USER_SCOPE_LOOKUP = '[Environment]::GetEnvironmentVariable("PADIEM_CHAT_NEWS_DRAFT_DIR", "User")'


def _driver(tmp: Path, code: str, env: dict[str, str] | None = None,
            user_dir: str = "") -> tuple[int, str]:
    text = SCRIPT.read_text(encoding="utf-8")
    step = _function(text, "Write-NewsDraftCandidates")
    assert step.count(USER_SCOPE_LOOKUP) == 1, "user-scope lookup moved: update USER_SCOPE_LOOKUP"
    step = step.replace(USER_SCOPE_LOOKUP, "'" + user_dir.replace("'", "''") + "'")
    driver = tmp / "driver.ps1"
    driver.write_text(
        "$ErrorActionPreference = \"Stop\"\n"
        + _function(text, "Write-Info") + "\n"
        + step + "\n"
        + code,
        encoding="utf-8-sig",
    )
    exe = _powershell_exe()
    if not exe:
        raise unittest.SkipTest("PowerShell is not available")
    script_arg = str(driver) if Path(exe).name.lower().startswith("powershell") else driver.as_posix()
    import os
    run_env = dict(os.environ)
    run_env.pop("PADIEM_CHAT_NEWS_DRAFT_DIR", None)
    if env:
        run_env.update(env)
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script_arg],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        env=run_env,
    )
    return result.returncode, (result.stdout or "") + (result.stderr or "")


class NewsDraftStepContracts(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")

    def test_step_runs_only_after_a_successful_real_release(self):
        call = self.text.index("Write-NewsDraftCandidates -RepoRoot")
        summary = self.text.index("Show-Summary")
        guard = self.text.index(
            "if (-not $DryRun -and $Script:PagesVerifyFailed.Count -eq 0) {")
        self.assertLess(summary, call)
        self.assertLess(guard, call)
        # 성공 조건 블록 안에서만 불린다: 다음 닫는 중괄호 전에 호출이 있다.
        block = self.text[guard:self.text.index("\n}", guard)]
        self.assertIn("Write-NewsDraftCandidates -RepoRoot", block)
        self.assertNotIn("[DRYRUN]", block)

    def test_failure_path_has_one_warning_destination_and_no_exit(self):
        helper = _function(self.text, "Write-NewsDraftCandidates")
        self.assertIn("catch {", helper)
        self.assertIn("NEWS_DRAFT_SKIP:", helper)
        # 함수 안에서 종료 코드를 바꾸는 문장이 없어야 한다($exit 변수는 무관).
        self.assertIsNone(re.search(r'(?m)^\s*exit\b', helper))
        self.assertNotIn("throw ", helper)

    def test_release_exit_code_path_is_unchanged(self):
        tail = self.text[self.text.index("Write-NewsDraftCandidates -RepoRoot"):]
        self.assertIn("if ($Script:PagesVerifyFailed.Count -gt 0) { exit 1 }", tail)
        self.assertNotIn("exit 2", tail)

    def test_placeholder_line_is_replaced_by_the_candidate_step(self):
        self.assertNotIn("next: write the release '새 소식' draft and publish it", self.text)
        self.assertIn("news_draft_candidates.py", self.text)

    def test_publishing_tool_is_never_invoked(self):
        self.assertNotIn("chat_news_publish.py", self.text)


class NewsDraftStepRuntimeContracts(unittest.TestCase):
    FAILURE_CODE = (
        "function global:python {\n"
        "    param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Rest)\n"
        "    Write-Output \"news_draft=skipped reason=synthetic_failure\"\n"
        "    $global:LASTEXITCODE = 3\n"
        "}\n"
        "Write-NewsDraftCandidates -RepoRoot \"R\" -Sha \"a\" -ReleaseLogPath \"L\"\n"
        "Write-Host \"AFTER_CALL\"\n"
    )
    # Reports a draft path inside the --out-dir it was called with (the real
    # candidate script's contract); the wrapper surfaces it as NEWS_DRAFT=.
    SUCCESS_CODE = (
        "function global:python {\n"
        "    param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Rest)\n"
        "    $idx = [array]::IndexOf($Rest, '--out-dir')\n"
        "    if ($idx -lt 0) { Write-Output 'news_draft=skipped reason=no_out_dir'; $global:LASTEXITCODE = 9; return }\n"
        "    Write-Output ('draft=' + $Rest[$idx + 1] + '/draft.md')\n"
        "    $global:LASTEXITCODE = 0\n"
        "}\n"
        "Write-NewsDraftCandidates -RepoRoot \"R\" -Sha \"a\" -ReleaseLogPath \"L\"\n"
        "Write-Host \"AFTER_CALL\"\n"
    )

    def _prepare(self, tmp: Path, with_script: bool = True) -> None:
        if with_script:
            (tmp / "news_draft_candidates.py").write_text("", encoding="utf-8")

    def test_script_failure_only_warns_and_the_driver_still_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._prepare(tmp)
            code, output = _driver(tmp, self.FAILURE_CODE)
            self.assertEqual(code, 0, output)
            self.assertIn("AFTER_CALL", output)
            self.assertIn("news_draft_skipped reason=dir_unset", output)
            self.assertNotIn("synthetic_failure", output)

    def test_missing_script_only_warns(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            drafts = tmp / "drafts"
            code, output = _driver(
                tmp,
                "Write-NewsDraftCandidates -RepoRoot \"R\" -Sha \"a\" -ReleaseLogPath \"L\"\n"
                "Write-Host \"AFTER_CALL\"\n",
                env={"PADIEM_CHAT_NEWS_DRAFT_DIR": str(drafts)},
            )
            self.assertEqual(code, 0, output)
            self.assertIn("AFTER_CALL", output)
            self.assertIn("NEWS_DRAFT_SKIP:", output)

    def test_unset_draft_dir_skips_without_writing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._prepare(tmp)
            code, output = _driver(tmp, self.SUCCESS_CODE)
            self.assertEqual(code, 0, output)
            self.assertIn("AFTER_CALL", output)
            self.assertIn("news_draft_skipped reason=dir_unset", output)
            self.assertNotIn("no_out_dir", output)
            self.assertNotIn("NEWS_DRAFT=", output)
            self.assertFalse((tmp / "deploy/chat-release/news_drafts").exists())

    def test_draft_dir_env_is_passed_through(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._prepare(tmp)
            drafts = tmp / "outside-drafts"
            code, output = _driver(
                tmp, self.SUCCESS_CODE,
                env={"PADIEM_CHAT_NEWS_DRAFT_DIR": str(drafts)},
            )
            self.assertEqual(code, 0, output)
            self.assertIn("AFTER_CALL", output)
            self.assertIn("NEWS_DRAFT=" + str(drafts) + "/draft.md", output)
            self.assertNotIn("news_draft_skipped", output)
            self.assertNotIn("no_out_dir", output)

    def test_user_scope_dir_is_used_when_the_process_has_none(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._prepare(tmp)
            drafts = tmp / "user-drafts"
            code, output = _driver(tmp, self.SUCCESS_CODE, user_dir=str(drafts))
            self.assertEqual(code, 0, output)
            self.assertIn("NEWS_DRAFT=" + str(drafts) + "/draft.md", output)

    def test_written_path_is_printed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._prepare(tmp)
            drafts = tmp / "outside-drafts"
            code, output = _driver(
                tmp,
                "function global:python {\n"
                "    param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Rest)\n"
                "    Write-Output \"draft=/tmp/2026-12-06-abcdef12.md\"\n"
                "    $global:LASTEXITCODE = 0\n"
                "}\n"
                "Write-NewsDraftCandidates -RepoRoot \"R\" -Sha \"a\" -ReleaseLogPath \"L\"\n",
                env={"PADIEM_CHAT_NEWS_DRAFT_DIR": str(drafts)},
            )
            self.assertEqual(code, 0, output)
            self.assertIn("NEWS_DRAFT=/tmp/2026-12-06-abcdef12.md", output)
            self.assertNotIn("NEWS_DRAFT_SKIP", output)


if __name__ == "__main__":
    unittest.main()
