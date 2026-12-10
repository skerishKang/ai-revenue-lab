"""Retention of per-release deploy copies (#9696): the rule, the guards, the record line.

Everything runs in throwaway folders; nothing reaches a host, a service or a real deploy
folder. Link cases are skipped where the platform cannot create symbolic links.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
HOST = HERE.parent
ENGINE_PATH = HOST / "prune_deploy_copies.py"
SHIM_PATH = HOST / "prune_previous_worktrees.py"
TIMEOUT = 60  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


engine = _load("prune_deploy_copies_under_test", ENGINE_PATH)
shim = _load("prune_previous_worktrees_under_test", SHIM_PATH)


def _can_link() -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(tmp, os.path.join(tmp, "probe"), target_is_directory=True)
        except (OSError, NotImplementedError):
            return False
    return True


LINKS = unittest.skipUnless(_can_link(), "this platform cannot create symbolic links")
FILE_BYTES = 1000


def sha(index: int) -> str:
    return "%040x" % index


def make_copies(root: Path, count: int, newest_is_high: bool = True) -> list:
    """count fake <sha> copies; mtime orders them, and index order is the name order."""
    root.mkdir(parents=True, exist_ok=True)
    names = []
    for index in range(count):
        copy = root / sha(index)
        (copy / "apps").mkdir(parents=True)
        (copy / "apps" / "app.txt").write_bytes(b"x" * FILE_BYTES)
        stamp = 1_600_000_000 + (index if newest_is_high else -index) * 10
        os.utime(copy, (stamp, stamp))
        names.append(copy.name)
    return names


def names_in(root: Path) -> list:
    return sorted(entry for entry in os.listdir(root))


class EngineCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.base = self.tmp / "deploy"
        self.src = self.base / "src"
        self.previous = self.base / "previous"
        self.exe_root = self.tmp / "oracle-mesh"
        self.exe = self.exe_root / "src"

    def target(self, label: str, root: Path, within: Path, keep: object) -> object:
        return engine.Target(label, str(root), str(within), keep)

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", str(ENGINE_PATH), *args],
            capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT, check=False,
        )


class KeepRuleTest(EngineCase):
    def test_thirty_copies_keep_the_newest_twenty(self) -> None:
        make_copies(self.src, 30)
        (self.src / "keep-me").mkdir()
        (self.src / ".stage-abc123").mkdir()
        (self.src / "notes.txt").write_text("operator file", encoding="utf-8")
        report = engine.prune([self.target("src", self.src, self.base, 20)])
        self.assertEqual(report.removed, {"src": 10})
        self.assertEqual(report.freed, 10 * FILE_BYTES)
        kept = [sha(index) for index in range(10, 30)]
        self.assertEqual(names_in(self.src), sorted(kept + ["keep-me", ".stage-abc123", "notes.txt"]))

    def test_age_is_the_modification_time_not_the_name(self) -> None:
        make_copies(self.src, 25, newest_is_high=False)
        engine.prune([self.target("src", self.src, self.base, 20)])
        self.assertEqual(names_in(self.src), sorted(sha(index) for index in range(20)))

    def test_nothing_is_removed_while_the_count_fits(self) -> None:
        make_copies(self.src, 20)
        report = engine.prune([self.target("src", self.src, self.base, 20)])
        self.assertEqual(report.removed_total, 0)
        self.assertEqual(len(names_in(self.src)), 20)

    def test_this_deploy_and_the_rollback_target_survive_and_count_toward_keep(self) -> None:
        make_copies(self.previous, 12)
        report = engine.prune([self.target("previous", self.previous, self.base, 5)],
                              protect=[sha(0), sha(1)])
        self.assertEqual(report.removed, {"previous": 7})
        self.assertEqual(names_in(self.previous), sorted([sha(0), sha(1), sha(9), sha(10), sha(11)]))

    def test_the_numbers_are_the_requested_defaults(self) -> None:
        text = (HOST / "deploy_from_main.sh").read_text(encoding="utf-8")
        self.assertIn("PADIEM_COM2_KEEP_SOURCE_COPIES:-20}", text)
        self.assertIn("PADIEM_COM2_KEEP_PREVIOUS_COPIES:-5}", text)
        # Removal is the default; only an explicit dry-run previews.
        self.assertIn("copy_prune=${PADIEM_COM2_COPY_PRUNE:-1}", text)
        self.assertEqual(shim.KEEP, 5)

    @LINKS
    def test_a_link_into_an_old_copy_keeps_it_however_old(self) -> None:
        make_copies(self.src, 30)
        make_copies(self.exe, 25)
        chat = self.tmp / "chat-root"
        queue = self.tmp / "queue-root"
        chat.mkdir()
        queue.mkdir()
        os.symlink(self.src / sha(0) / "apps", chat / "app", target_is_directory=True)
        os.symlink(self.src / sha(1) / "apps", queue / "app", target_is_directory=True)
        kagent = self.tmp / "kagent-src"
        os.symlink(self.exe / sha(2), kagent, target_is_directory=True)
        report = engine.prune(
            [self.target("src", self.src, self.base, 20), self.target("executor", self.exe, self.exe_root, 20)],
            protect=[sha(3), sha(4)], live=[chat, queue, kagent, self.tmp / "absent-root"])
        held = [sha(index) for index in range(5)]
        newest = [sha(index) for index in range(15, 30)]
        self.assertEqual(names_in(self.src), sorted(held + newest))
        self.assertEqual(report.removed["src"], 10)
        self.assertEqual(names_in(self.exe), sorted(held + [sha(index) for index in range(10, 25)]))

    @LINKS
    def test_a_link_chain_is_read_to_its_end(self) -> None:
        make_copies(self.src, 25)
        hop = self.tmp / "hop"
        os.symlink(self.src / sha(0), hop, target_is_directory=True)
        live = self.tmp / "live-app"
        os.symlink(hop, live, target_is_directory=True)
        engine.prune([self.target("src", self.src, self.base, 20)], live=[live])
        self.assertIn(sha(0), names_in(self.src))


class PathGuardTest(EngineCase):
    def test_a_target_outside_the_deploy_folder_stops_every_target(self) -> None:
        make_copies(self.src, 30)
        elsewhere = self.tmp / "elsewhere" / "previous"
        make_copies(elsewhere, 8)
        with self.assertRaises(engine.Abort) as stop:
            engine.prune([self.target("src", self.src, self.base, 20),
                          self.target("previous", elsewhere, self.base, 5)])
        self.assertEqual((stop.exception.reason, stop.exception.target), ("OUTSIDE_DEPLOY_DIR", "previous"))
        self.assertEqual(len(names_in(self.src)), 30)
        self.assertEqual(len(names_in(elsewhere)), 8)

    def test_the_command_reports_the_stop_and_exits_two(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        make_copies(elsewhere, 8)
        done = self.cli("--target", "src", str(elsewhere), str(self.base), "3")
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertRegex(done.stdout.strip(), r"^COPY_PRUNE=ABORT reason=OUTSIDE_DEPLOY_DIR target=src removed=0 ")
        self.assertEqual(len(names_in(elsewhere)), 8)

    def test_the_folder_itself_may_not_be_the_deploy_folder(self) -> None:
        make_copies(self.base, 5)
        with self.assertRaises(engine.Abort) as stop:
            engine.prune([self.target("src", self.base, self.base, 1)])
        self.assertEqual(stop.exception.reason, "OUTSIDE_DEPLOY_DIR")
        self.assertEqual(len(names_in(self.base)), 5)

    @LINKS
    def test_a_root_that_is_a_link_stops(self) -> None:
        real = self.base / "real-src"
        make_copies(real, 5)
        os.symlink(real, self.src, target_is_directory=True)
        with self.assertRaises(engine.Abort) as stop:
            engine.prune([self.target("src", self.src, self.base, 1)])
        self.assertEqual(stop.exception.reason, "ROOT_IS_LINK")
        self.assertEqual(len(names_in(real)), 5)

    @LINKS
    def test_links_are_never_followed_or_removed(self) -> None:
        make_copies(self.src, 25)
        victim = self.tmp / "victim"
        (victim / "data").mkdir(parents=True)
        (victim / "data" / "precious.txt").write_text("keep", encoding="utf-8")
        os.symlink(victim, self.src / sha(900), target_is_directory=True)
        os.symlink(victim, self.src / sha(0) / "escape", target_is_directory=True)
        os.utime(self.src / sha(0), (1_600_000_000, 1_600_000_000))  # the new entry touched it
        report = engine.prune([self.target("src", self.src, self.base, 20)])
        self.assertEqual(report.links, 1)
        self.assertTrue((victim / "data" / "precious.txt").is_file())
        self.assertTrue(os.path.islink(self.src / sha(900)))
        self.assertNotIn(sha(0), names_in(self.src))
        self.assertEqual(report.removed["src"], 5)

    def test_bad_settings_stop_before_anything_is_removed(self) -> None:
        make_copies(self.src, 30)
        for keep in ("0", "-3", "many", ""):
            with self.assertRaises(engine.Abort) as stop:
                engine.prune([self.target("src", self.src, self.base, keep)])
            self.assertEqual(stop.exception.reason, "INVALID_KEEP", keep)
        with self.assertRaises(engine.Abort) as stop:
            engine.prune([self.target("src", self.src, self.base, 20)], protect=["HEAD"])
        self.assertEqual(stop.exception.reason, "INVALID_PROTECT")
        with self.assertRaises(engine.Abort) as stop:
            engine.prune([self.target("src", self.src, "", 20)])
        self.assertEqual(stop.exception.reason, "INVALID_TARGET")
        self.assertEqual(len(names_in(self.src)), 30)

    def test_a_folder_that_does_not_exist_is_nothing_to_do(self) -> None:
        report = engine.prune([self.target("previous", self.previous, self.base, 5)])
        self.assertEqual(report.removed_total, 0)


class RecordTest(EngineCase):
    def test_one_record_line_names_the_count_and_the_space(self) -> None:
        make_copies(self.src, 30)
        make_copies(self.previous, 8)
        done = self.cli("--target", "src", str(self.src), str(self.base), "20",
                        "--target", "previous", str(self.previous), str(self.base), "5",
                        "--protect", sha(0))
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1, done.stdout)
        self.assertEqual(
            lines[0],
            "COPY_PRUNE=PASS removed=13 freed_bytes=%d removed_src=10 removed_previous=3 "
            "swept=0 links_skipped=0 failed=0 keep=src:20,previous:5" % (13 * FILE_BYTES))
        self.assertIn(sha(0), names_in(self.previous))
        self.assertIn(sha(0), names_in(self.src))
        self.assertEqual(len(names_in(self.previous)), 5)

    def test_a_dry_run_reports_and_deletes_nothing(self) -> None:
        make_copies(self.src, 30)
        done = self.cli("--dry-run", "--target", "src", str(self.src), str(self.base), "20")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            done.stdout.strip(),
            "COPY_PRUNE=DRYRUN would_remove=10 would_free_bytes=10000 would_remove_src=10 "
            "swept=0 links_skipped=0 failed=0 keep=src:20")
        self.assertEqual(len(names_in(self.src)), 30)

    def test_a_copy_that_cannot_be_deleted_never_looks_like_a_finished_mirror(self) -> None:
        make_copies(self.src, 25)
        with mock.patch.object(engine.shutil, "rmtree", side_effect=OSError("disk error")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = engine.main(["--target", "src", str(self.src), str(self.base), "20"])
        self.assertEqual(code, 1)
        self.assertIn("COPY_PRUNE=PARTIAL", out.getvalue())
        self.assertIn("failed=5", out.getvalue())
        left = names_in(self.src)
        self.assertEqual([name for name in left if re.fullmatch(r"[0-9a-f]{40}", name)],
                         sorted(sha(index) for index in range(5, 25)))
        self.assertEqual(len([name for name in left if name.startswith(".removing-")]), 5)
        again = engine.prune([self.target("src", self.src, self.base, 20)])
        self.assertEqual(again.swept, 5)
        self.assertFalse([name for name in names_in(self.src) if name.startswith(".removing-")])

    def test_the_older_entry_point_keeps_its_api_and_the_new_default(self) -> None:
        make_copies(self.previous, 12)
        (self.previous / "old-named").mkdir()
        removed = shim.prune(self.previous, sha(0))
        self.assertEqual(removed, 8)
        self.assertEqual(len([n for n in names_in(self.previous) if n != "old-named"]), 4)
        self.assertIn(sha(0), names_in(self.previous))


if __name__ == "__main__":
    unittest.main()
