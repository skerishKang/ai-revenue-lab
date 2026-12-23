"""Offline packaging checks for the mesh-queue-backup kit; never install anything."""
import contextlib
import importlib.util
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
# The shared locator: PATH git.exe based, probe-verified, never the WSL entry
# point; without one the bash checks skip with a reason.
_TEST_BASH_SPEC = importlib.util.spec_from_file_location(
    "_padiem_test_bash_locator",
    HERE.parents[2] / "tests" / "_test_bash_locator.py")
_test_bash = importlib.util.module_from_spec(_TEST_BASH_SPEC)
_TEST_BASH_SPEC.loader.exec_module(_test_bash)
BASH, BASH_SKIP_REASON = _test_bash.locate_test_bash()


@unittest.skipIf(BASH is None, BASH_SKIP_REASON)
class Packaging(unittest.TestCase):
    def test_installer_is_dry_run_by_default_and_never_starts_or_enables(self):
        subprocess.run([BASH, "-n", "install.sh"], cwd=HERE, check=True)
        for arguments in ([], ["--dry-run"]):
            result = subprocess.run(
                [BASH, "install.sh", *arguments],
                cwd=HERE, check=True, text=True, capture_output=True, encoding="utf-8",
            )
            self.assertIn("MESH_QUEUE_BACKUP_INSTALL=DRY_RUN", result.stdout)
            self.assertIn("START_SERVICE=NO", result.stdout)
            self.assertIn("ENABLE_SERVICE=NO", result.stdout)
            self.assertIn("DB_TOUCHED=NO", result.stdout)
        source = (HERE / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn("systemctl start", source)
        self.assertNotIn("systemctl enable", source)
        # The kit never touches the queue database; the script's own read-only
        # SQLite access is the only path to it.
        self.assertNotIn("sqlite3", source)

    def test_backup_script_matches_the_host_contract(self):
        script = (HERE / "backup.sh").read_text(encoding="utf-8")
        # Configuration comes from the three environment names and their
        # documented defaults — never from embedded credentials or hosts.
        for name in ("MESH_QUEUE_DB_PATH", "MESH_QUEUE_BACKUP_DIR", "MESH_QUEUE_BACKUP_KEEP"):
            self.assertIn(name, script)
        self.assertIn("VACUUM INTO", script)
        self.assertIn("PRAGMA integrity_check", script)
        self.assertIn("mode=ro", script)
        for secret_mark in ("password", "token", "secret", "api_key"):
            self.assertNotRegex(script.lower(), secret_mark)

    @staticmethod
    def _queue_database(path):
        with contextlib.closing(sqlite3.connect(path)) as db:
            for table in ("oracle_mesh_dispatch", "pc_device_links",
                          "pc_pairing_codes", "mesh_device_presence"):
                db.execute(f"CREATE TABLE {table} (text)")
            db.executemany("INSERT INTO oracle_mesh_dispatch VALUES (?)", [("x" * 4000,)] * 500)
            db.commit()

    def _run_backup(self, root, *, before=""):
        environ = {**os.environ, "MESH_QUEUE_DB_PATH": (root / "queue.sqlite3").as_posix(),
                   "MESH_QUEUE_BACKUP_DIR": (root / "copies").as_posix()}
        return subprocess.run(
            [BASH, "-c", before + "bash ./backup.sh"], cwd=HERE, env=environ,
            text=True, capture_output=True, encoding="utf-8")

    @unittest.skipIf(os.name == "nt", "the file size limit that stands in for a full disk is POSIX")
    def test_a_copy_cut_short_by_a_full_disk_never_looks_like_a_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self._queue_database(root / "queue.sqlite3")
            result = self._run_backup(root, before="trap '' XFSZ; ulimit -f 256; ")
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("MESH_QUEUE_BACKUP=FAILED", result.stdout)
            self.assertEqual(list((root / "copies").iterdir()), [])

    @unittest.skipIf(os.name == "nt", "runs the host's own backup script")
    def test_a_finished_copy_opens_and_takes_its_real_name(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self._queue_database(root / "queue.sqlite3")
            result = self._run_backup(root)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            copies = list((root / "copies").iterdir())
            self.assertEqual(len(copies), 1, copies)
            self.assertRegex(copies[0].name, r"^queue-\d{8}-\d{6}\.sqlite$")
            with contextlib.closing(sqlite3.connect(copies[0])) as copy:
                self.assertEqual(
                    copy.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch").fetchone()[0], 500)

    def test_the_queue_app_ships_the_same_script(self):
        shipped = HERE.parents[2] / "apps" / "padiem-mesh-queue" / "deploy" / "backup.sh"
        self.assertEqual((HERE / "backup.sh").read_bytes(), shipped.read_bytes())

    def test_unit_and_timer_match_the_installed_host_files(self):
        unit = (HERE / "padiem-mesh-queue-backup.service").read_text(encoding="utf-8")
        self.assertIn("Type=oneshot", unit)
        self.assertIn("User=padiem-mesh", unit)
        self.assertIn("ExecStart=/opt/padiem/mesh-queue/backup.sh", unit)
        self.assertNotIn("0.0.0.0", unit)
        timer = (HERE / "padiem-mesh-queue-backup.timer").read_text(encoding="utf-8")
        self.assertIn("OnCalendar=04:35", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("WantedBy=timers.target", timer)

    def test_readme_carries_the_restore_checklist_line(self):
        readme = (HERE / "README.md").read_text(encoding="utf-8")
        self.assertIn("백업 스크립트 존재와 실행 권한 확인", readme)
        self.assertIn("install.sh --apply", readme)


if __name__ == "__main__":
    unittest.main()
