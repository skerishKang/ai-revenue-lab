"""The rollback copy a deploy writes holds what a rollback installs from, and nothing else.

2026-12-25: every deploy wrote the whole repository again (1059 MB, 18976 files) on the disk
the running PC queue uses, and the queue answered nothing for about the time that took. A
service is installed from SOURCE_PATHS, forward and back, so that is what the copy carries.
"""
from __future__ import annotations

import re
import unittest

from deploy_harness import REPO, SCRIPT, DeployHarness

OUTSIDE = "packages/shared/placeholder.txt"
INSTALLERS = REPO / "deploy/host-com2"


def source_paths() -> list[str]:
    text = SCRIPT.read_text(encoding="utf-8")
    block = re.search(r"^SOURCE_PATHS=\(\n(.*?)^\)", text, re.M | re.S)
    return block.group(1).split()


class PreviousCopyTest(DeployHarness):
    scenario = "chat"

    def _copy(self):
        return self.previous / self.first

    def _mark(self):
        return self.previous / f".partial-{self.first}"

    def _files(self) -> set[str]:
        root = self._copy()
        return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()} - {".git"}

    def _expected(self) -> set[str]:
        listed = self._git(str(self.ops), "ls-tree", "-r", "--name-only", self.first, "--", *source_paths())
        return set(listed.splitlines())

    def test_the_copy_is_every_installed_path_of_the_old_release_and_no_other(self) -> None:
        result = self._run_apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self._files(), self._expected())
        self.assertNotIn(OUTSIDE, self._files())
        for name in self._files():
            self.assertEqual((self._copy() / name).read_text(encoding="utf-8").strip(),
                             self._git(str(self.ops), "show", f"{self.first}:{name}").strip(), name)
        self.assertFalse(self._mark().exists())
        self.assertIn("COM2_DEPLOY_PREVIOUS_COPY=WRITTEN SECONDS=", result.stdout)

    def test_a_copy_that_is_already_whole_is_not_written_again(self) -> None:
        # An older deploy's copy: the whole repository, and no mark beside it.
        self._git(str(self.ops), "worktree", "add", "--detach", "-q", str(self._copy()), self.first)
        result = self._run_apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self._copy() / OUTSIDE).is_file())
        self.assertNotIn("PREVIOUS_COPY=WRITTEN", result.stdout)

    def test_a_copy_a_cut_off_run_left_half_written_is_written_again(self) -> None:
        self._git(str(self.ops), "worktree", "add", "--no-checkout", "--detach", "-q",
                  str(self._copy()), self.first)
        self._mark().write_text("", encoding="utf-8")
        self.assertEqual(self._files(), set())
        result = self._run_apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self._files(), self._expected())
        self.assertFalse(self._mark().exists())

    def test_chat_goes_back_to_that_copy(self) -> None:
        self._fail_service("chat", 999)
        result = self._run_apply()
        self.assertIn("chat:ROLLBACK", result.stdout, result.stderr)
        self.assertIn(f"install chat --apply --source-root {self._copy().as_posix()}", self._calls())
        self.assertEqual(self._files(), self._expected())


class InstalledPathsAreListedTest(unittest.TestCase):
    """What an installer reads from its source root is in the list, so it is in the copy."""

    def test_every_path_the_installers_read_from_the_source_root_is_listed(self) -> None:
        listed = source_paths()
        seen = 0
        for name in ("chat", "b14", "mesh-queue-backup"):
            text = (INSTALLERS / name / "install.sh").read_text(encoding="utf-8")
            wanted = set(re.findall(r"(?<![\w./-])((?:apps|packages)/[\w./-]+)", text))
            seen += len(wanted)
            for path in sorted(wanted):
                self.assertTrue(any(path == root or path.startswith(root + "/") for root in listed),
                                f"{name}/install.sh reads {path}, which no copy carries")
        self.assertGreater(seen, 10)
        for path in listed:
            self.assertTrue((REPO / path).exists(), path)


if __name__ == "__main__":
    unittest.main()
