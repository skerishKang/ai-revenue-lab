"""새 소식 초안 후보 스크립트의 계약.

가짜 git 저장소(시험 안에서 만든다)만 쓴다. 두 SHA 사이의 squash·merge 머지 PR
추출, 경로 분류 규칙, 꺼진 기능 표시, 결과 파일 형식, 직전 SHA 를 못 찾았을 때의
"범위 확인 못 함" 을 고정한다. 분류 규칙을 일부러 끈 변형을 시험이 잡는지도
확인한다.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "news_draft_candidates.py"

BASE_DATE = "2026-12-06T10:00:00+0900"


def _run_git(repo: Path, *args: str, env: dict | None = None) -> str:
    full = os.environ.copy()
    full.update(env or {})
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", env=full,
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc.stdout


def _commit(repo: Path, message: str, files: dict[str, str], date: str = BASE_DATE) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _run_git(repo, "add", "-A")
    # -F - 로 메시지를 넘기려면 stdin 이 필요하다. run() 을 직접 쓴다.
    proc = subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "--no-verify", "-F", "-"],
        input=message, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date},
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return _run_git(repo, "rev-parse", "HEAD").strip()


def _new_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    _run_git(repo, "init", "-q", "-b", "main")
    _run_git(repo, "config", "user.email", "test@example.invalid")
    _run_git(repo, "config", "user.name", "Test Fixture")
    return repo


def _fixture(root: Path) -> tuple[Path, str]:
    """화면·인증 화면·PC·서버·도구·꺼진 기능·PR 없는 커밋을 한 저장소에 담는다."""
    repo = _new_repo(root)
    base = _commit(repo, "chore: base (#100)", {"apps/padiem-chat/app/base.py": "x = 1\n"})
    _commit(repo, "fix(chat): 화면 글자를 고친다 (#101)",
            {"apps/padiem-chat/static/index.html": "<p>hi</p>\n"})
    _commit(repo, "feat(auth): 로그인 화면을 바꾼다 (#102)",
            {"apps/padiem-auth/skin.mjs": "export const skin = 1;\n"})
    _commit(repo, "chore(pc): 연결 프로그램을 고친다 (#103)",
            {"apps/claw-connect/claw_connect/x.py": "VALUE = 1\n"})
    _commit(repo, "fix(chat): 서버 계산을 고친다 (#104)",
            {"apps/padiem-chat/app/calc.py": "VALUE = 2\n"})
    _commit(repo, "test(chat): 시험만 고친다 (#105)",
            {"apps/padiem-chat/tests/test_calc.py": "def test_x():\n    assert True\n"})
    _commit(repo, "feat(pc): 접속 문, 스위치 꺼짐 (#106)",
            {"apps/padiem-chat/app/helper_door.py": "DOOR = False\n"})
    _commit(repo, "docs: 문서만 고친다 (#107)", {"docs/ops/note.md": "note\n"})
    _commit(repo, "wip: PR 번호 없는 작업", {"apps/padiem-chat/app/wip.py": "WIP = 1\n"})
    return repo, base


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )


def _section(text: str, title: str) -> str:
    body = text.split(f"## {title}", 1)[1]
    return body.split("\n## ", 1)[0]


class DraftCandidateContracts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo, self.base = _fixture(self.root)
        self.out = self.root / "drafts"
        self.logs = self.root / "logs"
        self.logs.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _draft(self, *extra: str) -> tuple[Path, str, str]:
        result = _run(self.repo, "--prev-sha", self.base, "--out-dir", str(self.out),
                      "--log-dir", str(self.logs), "--date", "2026-12-06", *extra)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = [line for line in result.stdout.splitlines() if line.startswith("draft=")]
        self.assertEqual(len(lines), 1, result.stdout)
        path = Path(lines[0].split("=", 1)[1])
        return path, path.read_text(encoding="utf-8"), result.stdout

    def test_writes_one_markdown_file_named_by_date_and_short_sha(self):
        head = _run_git(self.repo, "rev-parse", "HEAD").strip()
        path, text, stdout = self._draft()
        self.assertEqual(path.name, f"2026-12-06-{head[:8]}.md")
        self.assertTrue(path.parent == self.out)
        self.assertIn(f"- 이번 배포: `{head}`", text)
        self.assertIn(f"- 직전 배포: `{self.base}`", text)
        self.assertIn("`--prev-sha` 로 지정", text)
        self.assertIn("draft=", stdout)

    def test_classifies_by_changed_paths(self):
        _, text, _ = self._draft()
        self.assertIn("#101", _section(text, "화면 (static·React)"))
        self.assertIn("#102", _section(text, "인증 화면"))
        self.assertIn("#103", _section(text, "PC 연결 프로그램"))
        self.assertIn("#104", _section(text, "서버만"))
        self.assertIn("#105", _section(text, "시험·문서·CI·배포 도구만"))
        self.assertIn("#107", _section(text, "시험·문서·CI·배포 도구만"))
        # 꺼진 기능은 경로 분류는 그대로 두고 표시만 붙인다.
        self.assertIn("#106", _section(text, "서버만"))
        self.assertIn("#106 feat(pc): 접속 문, 스위치 꺼짐 — 꺼진 기능 — 제외 후보",
                      _section(text, "서버만"))

    def test_last_two_groups_are_marked_as_exclusion_candidates(self):
        _, text, _ = self._draft()
        self.assertIn("#104 fix(chat): 서버 계산을 고친다 — 제외 후보", _section(text, "서버만"))
        self.assertIn("#105 test(chat): 시험만 고친다 — 제외 후보",
                      _section(text, "시험·문서·CI·배포 도구만"))

    def test_requirements_and_build_files_are_tooling_only(self):
        # 의존성·빌드 목록은 화면이 아니라 제외 후보(도구만)다.
        _commit(self.repo, "chore(deps): 빌더 도구를 올린다 (#111)",
                {"apps/claw-connect/requirements-pc-document-parser-build.txt": "setuptools==84.1.0\n"})
        _, text, _ = self._draft()
        self.assertIn("#111", _section(text, "시험·문서·CI·배포 도구만"))
        self.assertNotIn("#111", _section(text, "PC 연결 프로그램"))

    def test_commits_without_a_pr_number_are_not_listed(self):
        _, text, _ = self._draft()
        self.assertNotIn("PR 번호 없는 작업", text)

    def test_disabled_feature_from_the_body_is_flagged(self):
        # 446 처럼 "기본 꺼짐" 이 본문에만 있는 커밋도 잡는다.
        _commit(self.repo,
                "fix(chat): 새 자가 복구를 넣는다 (#109)\n\n"
                "- 스위치 SELF_HEAL, 기본 꺼짐. 서버는 먼저 묻지 않는다.\n",
                {"apps/padiem-chat/app/self_heal.py": "ON = False\n"},
                date="2026-12-06T11:00:00+0900")
        _, text, _ = self._draft()
        self.assertIn("#109", _section(text, "서버만"))
        self.assertIn("꺼진 기능 — 제외 후보", _section(text, "서버만"))

    def test_switch_off_fix_is_not_flagged_as_a_disabled_feature(self):
        # "스위치가 꺼져 있어도 로그인은 된다" 같은 수정은 꺼진 기능이 아니다.
        _commit(self.repo, "fix(auth): 스위치가 꺼져 있어도 로그인이 확인 기록을 읽는다 (#110)",
                {"apps/padiem-auth/worker.mjs": "export const v = 2;\n"})
        _, text, _ = self._draft()
        server = _section(text, "서버만")
        self.assertIn("#110", server)
        self.assertIn("#110 fix(auth): 스위치가 꺼져 있어도 로그인이 확인 기록을 읽는다 — 제외 후보",
                      server)

    def test_existing_file_is_never_overwritten(self):
        first, _, _ = self._draft()
        second, _, _ = self._draft()
        self.assertNotEqual(first, second)
        self.assertEqual(second.name, first.stem + "-2.md")

    def test_dryrun_template_is_empty_and_uses_the_release_date(self):
        _, text, _ = self._draft()
        self.assertIn("## dry-run 명령 틀", text)
        template = _section(text, "dry-run 명령 틀 (제목·설명은 비워 둠)")
        self.assertIn("--version 2026.12.06 --kind improved --source none", template)
        self.assertIn('--title "" --detail ""', template)
        self.assertNotIn("--apply", template)
        self.assertIn("게시 전 사람이 고칠 것", text)

    def test_missing_previous_sha_writes_range_unknown_without_recent_prs(self):
        empty = self.root / "empty-logs"
        empty.mkdir()
        result = _run(self.repo, "--out-dir", str(self.out), "--log-dir", str(empty),
                      "--date", "2026-12-06")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = Path(result.stdout.split("draft=", 1)[1].strip().splitlines()[0])
        text = path.read_text(encoding="utf-8")
        self.assertIn("직전 배포: 확인 못 함 — **범위 확인 못 함**", text)
        self.assertIn("최근\n몇 개로 대신하지 않습니다", text)
        self.assertNotIn("#101", text)
        self.assertNotIn("#104", text)
        # 파일은 남기되, 분류 칸은 비어 있어야 한다.
        self.assertEqual(_section(text, "화면 (static·React)").strip(), "(없음)")

    def test_previous_sha_comes_from_the_last_successful_release_log(self):
        (self.logs / "release_7.log").write_text(
            "STEP 1/6\n  SHA=%s\nrelease complete; the summary below is the deploy record\n" % self.base,
            encoding="utf-8")
        # dry-run 로그와 실패 로그는 배포가 아니므로 건너뛴다.
        head = _run_git(self.repo, "rev-parse", "HEAD").strip()
        (self.logs / "release_8.dryrun.log").write_text(
            "  SHA=%s\nDRYRUN: nothing was deployed.\n" % head, encoding="utf-8")
        (self.logs / "release_9.log").write_text(
            "  SHA=%s\nSTEP5_FAIL: nope\n" % head, encoding="utf-8")
        result = _run(self.repo, "--out-dir", str(self.out), "--log-dir", str(self.logs),
                      "--date", "2026-12-06")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = Path(result.stdout.split("draft=", 1)[1].strip().splitlines()[0])
        text = path.read_text(encoding="utf-8")
        self.assertIn(f"- 직전 배포: `{self.base}`", text)
        self.assertIn("성공한 배포 감사 로그 `release_7.log`", text)

    def test_newer_log_with_a_non_ancestor_sha_is_skipped(self):
        head = _run_git(self.repo, "rev-parse", "HEAD").strip()
        _run_git(self.repo, "checkout", "-q", "-b", "side", self.base)
        side = _commit(self.repo, "side: not merged", {"apps/padiem-chat/static/side.html": "s\n"})
        _run_git(self.repo, "checkout", "-q", "main")
        (self.logs / "release_10.log").write_text(
            "  SHA=%s\nrelease complete\n" % side, encoding="utf-8")
        (self.logs / "release_11.log").write_text(
            "  SHA=%s\nrelease complete\n" % self.base, encoding="utf-8")
        result = _run(self.repo, "--out-dir", str(self.out), "--log-dir", str(self.logs),
                      "--sha", head, "--date", "2026-12-06")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = Path(result.stdout.split("draft=", 1)[1].strip().splitlines()[0])
        text = path.read_text(encoding="utf-8")
        self.assertIn(f"- 직전 배포: `{self.base}`", text)
        self.assertNotIn(f"- 직전 배포: `{side}`", text)

    def test_current_release_log_is_excluded(self):
        current = self.logs / "release_20.log"
        current.write_text("  SHA=%s\nrelease complete\n" % _run_git(self.repo, "rev-parse", "HEAD").strip(),
                           encoding="utf-8")
        (self.logs / "release_19.log").write_text(
            "  SHA=%s\nrelease complete\n" % self.base, encoding="utf-8")
        result = _run(self.repo, "--out-dir", str(self.out), "--log-dir", str(self.logs),
                      "--release-log", str(current), "--date", "2026-12-06")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = Path(result.stdout.split("draft=", 1)[1].strip().splitlines()[0])
        text = path.read_text(encoding="utf-8")
        self.assertIn(f"- 직전 배포: `{self.base}`", text)

    def test_explicit_previous_sha_that_is_not_an_ancestor_is_range_unknown(self):
        _run_git(self.repo, "checkout", "-q", "-b", "other", self.base)
        other = _commit(self.repo, "other: not merged", {"apps/padiem-chat/static/o.html": "o\n"})
        _run_git(self.repo, "checkout", "-q", "main")
        result = _run(self.repo, "--prev-sha", other, "--out-dir", str(self.out),
                      "--log-dir", str(self.logs), "--date", "2026-12-06")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = Path(result.stdout.split("draft=", 1)[1].strip().splitlines()[0])
        text = path.read_text(encoding="utf-8")
        self.assertIn("조상이 아님", text)
        self.assertNotIn("#101", text)


class MergeCommitAndMutationContracts(unittest.TestCase):
    def test_merge_commit_pr_title_comes_from_the_merge_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _new_repo(Path(tmp))
            base = _commit(repo, "chore: base (#100)", {"apps/padiem-chat/app/base.py": "x = 1\n"})
            _run_git(repo, "checkout", "-q", "-b", "side")
            _commit(repo, "side: 화면 작업", {"apps/padiem-chat/static/side.html": "<p>s</p>\n"})
            _run_git(repo, "checkout", "-q", "main")
            _commit(repo, "chore: main (#101)", {"apps/padiem-chat/app/m.py": "M = 1\n"})
            _run_git(repo, "merge", "-q", "--no-ff", "side", "-m",
                     "Merge pull request #200 from skerishKang/side\n\n사이드 화면 PR 제목")
            out = Path(tmp) / "drafts"
            logs = Path(tmp) / "logs"
            logs.mkdir()
            result = _run(repo, "--prev-sha", base, "--out-dir", str(out),
                          "--log-dir", str(logs), "--date", "2026-12-06")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            path = Path(result.stdout.split("draft=", 1)[1].strip().splitlines()[0])
            text = path.read_text(encoding="utf-8")
            self.assertIn("#200 사이드 화면 PR 제목", _section(text, "화면 (static·React)"))

    def test_disabling_the_screen_rule_is_caught(self):
        """분류 규칙을 끄면 이 시험이 실패한다(변이 가드).

        화면 경로 규칙 하나를 지운 사본으로 같은 입력을 돌리면 #101 이 더 이상
        화면으로 분류되지 않아야 한다. 규칙이 조용히 사라지면 여기서 잡힌다.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mutated = root / "news_draft_candidates.py"
            source = SCRIPT.read_text(encoding="utf-8")
            self.assertIn('"apps/padiem-chat/static/"', source)
            mutated.write_text(
                source.replace('"apps/padiem-chat/static/"', '"apps/not-a-screen/"'),
                encoding="utf-8")
            repo, base = _fixture(root)
            out = root / "drafts"
            logs = root / "logs"
            logs.mkdir()
            result = subprocess.run(
                [sys.executable, str(mutated), "--repo", str(repo), "--prev-sha", base,
                 "--out-dir", str(out), "--log-dir", str(logs), "--date", "2026-12-06"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            path = Path(result.stdout.split("draft=", 1)[1].strip().splitlines()[0])
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("#101", _section(text, "화면 (static·React)"))
            self.assertIn("#101", _section(text, "서버만"))


if __name__ == "__main__":
    unittest.main()
