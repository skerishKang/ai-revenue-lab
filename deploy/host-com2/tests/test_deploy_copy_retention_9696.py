"""Deploy-copy retention through the real deploy script (#9696).

Each case runs deploy_from_main.sh --apply against a throwaway repository with recording fakes
(the harness of test_deploy_from_main), after seeding fake <sha> copies and service links.
Nothing reaches a host, a service or a real deploy folder.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
_SPEC = importlib.util.spec_from_file_location("_harness_for_retention_9696", HERE / "test_deploy_from_main.py")
_HARNESS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_HARNESS)

TIMEOUT = 180  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)
BYTES = 1000
# What a run that only previews writes for the seeded folders below (20 copies, 20000 bytes).
DRYRUN_LINE = (
    "COM2_DEPLOY_COPY_PRUNE=DRYRUN would_remove=20 would_free_bytes=%d would_remove_src=11 "
    "would_remove_executor=5 would_remove_previous=4 swept=0 links_skipped=0 failed=0 "
    "keep=src:20,executor:20,previous:5" % (20 * BYTES))
SHA_DIR = re.compile(r"[0-9a-f]{40}")
LINKS = unittest.skipUnless(hasattr(os, "symlink"), "needs symbolic links")


def sha(index: int) -> str:
    return "%040x" % index


class RetentionHarness(_HARNESS.DeployHarness):
    scenario = "chat"

    def _write_base(self) -> None:
        super()._write_base()
        # The host's checkout carries the helper once a commit that has it is deployed.
        shutil.copy2(HERE.parent / "prune_deploy_copies.py", self.ops / "deploy/host-com2/prune_deploy_copies.py")

    def setUp(self) -> None:
        super().setUp()
        self.stage = self.previous.parent / "src"
        self.exe = self.tmp / "oracle-mesh" / "src"
        self.chat_root = self.tmp / "chat-root"
        self.env["PADIEM_COM2_CHAT_ROOT"] = self.chat_root.as_posix()
        # Deleting is the default. The cases below set the switch explicitly anyway; the
        # no-variable case pops it and checks the default itself.
        self.env["PADIEM_COM2_COPY_PRUNE"] = "1"

    def fake(self, root: Path, index: int) -> Path:
        copy = root / sha(index)
        (copy / "apps/padiem-chat/app").mkdir(parents=True)
        (copy / "apps/korean-ai-code-agent/src/kagent").mkdir(parents=True)
        (copy / "apps/padiem-chat/app" / "app.py").write_bytes(b"x" * BYTES)
        stamp = 1_600_000_000 + index * 10
        os.utime(copy, (stamp, stamp))
        return copy

    def seed(self) -> None:
        """30 mirrors, 25 executor releases and 8 rollback worktrees; services still run three old mirrors."""
        for index in range(30):
            self.fake(self.stage, index)
        for index in range(200, 225):
            self.fake(self.exe, index)
        for index in range(100, 108):
            self.fake(self.previous, index)
        self.chat_root.mkdir()
        (self.tmp / "chat-app").symlink_to(self.stage / sha(0) / "apps/padiem-chat/app", target_is_directory=True)
        (self.queue / "app").symlink_to(self.stage / sha(1) / "apps/padiem-chat/app", target_is_directory=True)
        (self.chat_root / "kagent").symlink_to(
            self.stage / sha(2) / "apps/korean-ai-code-agent/src/kagent", target_is_directory=True)

    def copies(self, root: Path) -> list:
        return sorted(name for name in os.listdir(root) if SHA_DIR.fullmatch(name))

    def apply(self):
        result = self._run_apply(timeout=TIMEOUT)
        return result, result.stdout + result.stderr

    def record(self, output: str) -> str:
        lines = [line for line in output.splitlines() if line.startswith("COM2_DEPLOY_COPY_PRUNE=")]
        self.assertEqual(len(lines), 1, output)
        return lines[0]


class RetentionApplyTest(RetentionHarness):
    @LINKS
    def test_a_successful_apply_keeps_the_rule_and_writes_one_record_line(self) -> None:
        self.seed()
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            self.record(output),
            "COM2_DEPLOY_COPY_PRUNE=PASS removed=20 freed_bytes=%d removed_src=11 removed_executor=5 "
            "removed_previous=4 swept=0 links_skipped=0 failed=0 keep=src:20,executor:20,previous:5" % (20 * BYTES))
        # This deploy's mirror, and the three the services still run, stay though they are the oldest.
        kept = {self.second, sha(0), sha(1), sha(2)} | {sha(index) for index in range(14, 30)}
        self.assertEqual(set(self.copies(self.stage)), kept)
        self.assertEqual(self.copies(self.exe), [sha(index) for index in range(205, 225)])
        # The rollback source (the release this run replaced) stays; four of the older rollbacks follow it.
        self.assertEqual(set(self.copies(self.previous)), {self.first} | {sha(index) for index in range(104, 108)})
        self.assertLess(output.index("COM2_DEPLOY_SUMMARY="), output.index("COM2_DEPLOY_COPY_PRUNE="))
        self.assertIn("COM2_DEPLOY_PREVIOUS_CHECKOUT=", output)

    @LINKS
    def test_the_rollback_target_survives_even_when_every_other_copy_is_newer(self) -> None:
        # The release this run replaced is the rollback source: its mirror, its executor release and
        # its worktree stay however old they look. Every other copy is made newer than it here.
        self.seed()
        future = 4_100_000_000
        for root in (self.stage, self.exe, self.previous):
            for name in self.copies(root):
                os.utime(root / name, (future, future))
        for root in (self.stage, self.exe):
            held = root / self.first
            (held / "apps").mkdir(parents=True)
            (held / "apps" / "app.py").write_bytes(b"x" * BYTES)
            os.utime(held, (1_000_000_000, 1_000_000_000))
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.record(output)
        self.assertIn(self.first, self.copies(self.stage))
        self.assertIn(self.first, self.copies(self.exe))
        self.assertIn(self.first, self.copies(self.previous))
        self.assertEqual(len(self.copies(self.previous)), 5)
        self.assertEqual(len(self.copies(self.exe)), 20)

    @LINKS
    def test_the_count_comes_from_the_environment(self) -> None:
        self.seed()
        self.env["PADIEM_COM2_KEEP_SOURCE_COPIES"] = "5"
        self.env["PADIEM_COM2_KEEP_PREVIOUS_COPIES"] = "2"
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("keep=src:5,executor:5,previous:2", self.record(output))
        self.assertEqual(set(self.copies(self.stage)), {self.second, sha(0), sha(1), sha(2), sha(29)})
        self.assertEqual(self.copies(self.exe), [sha(index) for index in range(220, 225)])
        self.assertEqual(set(self.copies(self.previous)), {self.first, sha(107)})

    @LINKS
    def test_the_switch_turns_it_off(self) -> None:
        self.seed()
        self.env["PADIEM_COM2_COPY_PRUNE"] = "0"
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(self.record(output), "COM2_DEPLOY_COPY_PRUNE=OFF reason=SWITCH")
        self.assertEqual((len(self.copies(self.stage)), len(self.copies(self.exe)), len(self.copies(self.previous))),
                         (31, 25, 9))

    @LINKS
    def test_the_dry_run_switch_reports_and_removes_nothing(self) -> None:
        self.seed()
        self.env["PADIEM_COM2_COPY_PRUNE"] = "dry-run"
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(self.record(output), DRYRUN_LINE)
        self.assertEqual((len(self.copies(self.stage)), len(self.copies(self.exe)), len(self.copies(self.previous))),
                         (31, 25, 9))

    @LINKS
    def test_without_the_variable_a_run_removes_over_the_retention_rule(self) -> None:
        self.seed()
        self.env.pop("PADIEM_COM2_COPY_PRUNE", None)
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        # No variable behaves exactly like the explicit switch-on run: same record, same kept set.
        self.assertEqual(
            self.record(output),
            "COM2_DEPLOY_COPY_PRUNE=PASS removed=20 freed_bytes=%d removed_src=11 removed_executor=5 "
            "removed_previous=4 swept=0 links_skipped=0 failed=0 keep=src:20,executor:20,previous:5" % (20 * BYTES))
        kept = {self.second, sha(0), sha(1), sha(2)} | {sha(index) for index in range(14, 30)}
        self.assertEqual(set(self.copies(self.stage)), kept)
        self.assertEqual(self.copies(self.exe), [sha(index) for index in range(205, 225)])
        self.assertEqual(set(self.copies(self.previous)), {self.first} | {sha(index) for index in range(104, 108)})
        self.assertEqual((len(self.copies(self.stage)), len(self.copies(self.exe)), len(self.copies(self.previous))),
                         (20, 20, 5))
        self.assertTrue((self.stage / sha(29)).is_dir())
        self.assertFalse((self.stage / sha(3)).exists())

    @LINKS
    def test_a_value_the_script_does_not_know_never_deletes(self) -> None:
        self.seed()
        self.env["PADIEM_COM2_COPY_PRUNE"] = "maybe"
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("COM2_DEPLOY_COPY_PRUNE_SWITCH=UNKNOWN treated as dry-run", result.stderr)
        self.assertEqual(self.record(output), DRYRUN_LINE)
        self.assertEqual((len(self.copies(self.stage)), len(self.copies(self.exe)), len(self.copies(self.previous))),
                         (31, 25, 9))

    @LINKS
    def test_on_turns_the_removal_on_like_one(self) -> None:
        self.seed()
        self.env["PADIEM_COM2_COPY_PRUNE"] = "on"
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.assertRegex(self.record(output), r"^COM2_DEPLOY_COPY_PRUNE=PASS removed=20 ")
        self.assertEqual((len(self.copies(self.stage)), len(self.copies(self.exe)), len(self.copies(self.previous))),
                         (20, 20, 5))

    @LINKS
    def test_a_failed_deploy_removes_nothing(self) -> None:
        self.seed()
        self._fail_service("chat", 999)
        result, output = self.apply()
        self.assertEqual(result.returncode, 1, output)
        self.assertIn("chat:ROLLBACK", output)
        self.assertNotIn("COM2_DEPLOY_COPY_PRUNE", output)
        self.assertEqual((len(self.copies(self.stage)), len(self.copies(self.exe)), len(self.copies(self.previous))),
                         (31, 25, 9))

    @LINKS
    def test_a_mirror_outside_the_deploy_folder_stops_the_run_and_the_deploy_still_passes(self) -> None:
        self.seed()
        outside = self.tmp / "elsewhere-src"
        for index in range(30):
            self.fake(outside, index)
        self.env["PADIEM_COM2_SOURCE_DIR"] = outside.as_posix()
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("COM2_DEPLOY_COPY_PRUNE=ABORT reason=OUTSIDE_DEPLOY_DIR target=src removed=0 ", self.record(output))
        self.assertEqual(len(self.copies(outside)), 30 + 1)
        self.assertEqual((len(self.copies(self.exe)), len(self.copies(self.previous))), (25, 9))

    @LINKS
    def test_a_link_entry_is_neither_followed_nor_removed(self) -> None:
        self.seed()
        victim = self.tmp / "victim"
        (victim / "data").mkdir(parents=True)
        (victim / "data" / "precious.txt").write_text("keep", encoding="utf-8")
        (self.stage / sha(900)).symlink_to(victim, target_is_directory=True)
        (self.stage / sha(5) / "escape").symlink_to(victim, target_is_directory=True)
        os.utime(self.stage / sha(5), (1_600_000_050, 1_600_000_050))
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("links_skipped=1", self.record(output))
        self.assertTrue((victim / "data" / "precious.txt").is_file())
        self.assertTrue((self.stage / sha(900)).is_symlink())
        self.assertNotIn(sha(5), os.listdir(self.stage))


class RetentionWithoutHelperTest(_HARNESS.DeployHarness):
    scenario = "chat"

    def test_a_checkout_without_the_helper_says_so_and_the_deploy_still_passes(self) -> None:
        # The deploy that lands this change runs the script the old checkout had.
        result = self._run_apply(timeout=TIMEOUT)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("COM2_DEPLOY_COPY_PRUNE=SKIPPED reason=HELPER_MISSING", output)
        self.assertIn("COM2_DEPLOY_SUMMARY=chat:PASS", output)


class RetentionCheckoutOnlyTest(RetentionHarness):
    scenario = "deploy_script_only"

    @LINKS
    def test_a_script_only_apply_prunes_the_rollback_copies_it_just_added(self) -> None:
        for index in range(100, 108):
            self.fake(self.previous, index)
        result, output = self.apply()
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("COM2_DEPLOY_CHECKOUT_ONLY=YES", output)
        self.assertIn("removed_previous=4", self.record(output))
        self.assertEqual(set(self.copies(self.previous)), {self.first} | {sha(index) for index in range(104, 108)})


class RetentionConventionTest(unittest.TestCase):
    def test_every_numeric_bound_carries_a_reason_and_the_scanner_finds_none(self) -> None:
        scan_path = REPO / ".github" / "scripts" / "tier_limit_scan.py"
        spec = importlib.util.spec_from_file_location("_tier_limit_scan_9696", scan_path)
        scan = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scan)
        for name in ("prune_deploy_copies.py", "prune_previous_worktrees.py", "check_running_trees.py"):
            source = (HERE.parent / name).read_text(encoding="utf-8")
            self.assertEqual(list(scan.python_findings(source)), [], name)
        script = (HERE.parent / "deploy_from_main.sh").read_text(encoding="utf-8")
        for variable in ("PADIEM_COM2_KEEP_SOURCE_COPIES", "PADIEM_COM2_KEEP_PREVIOUS_COPIES"):
            line = next(row for row in script.splitlines() if row.startswith(("keep_source_copies=", "keep_previous_copies="))
                        and variable in row)
            self.assertTrue(scan.KEEP.search(line), line)


if __name__ == "__main__":
    unittest.main()
