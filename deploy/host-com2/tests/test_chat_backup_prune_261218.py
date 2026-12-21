"""Chat migration backup retention (#12-18 representative decision).

The prune function is sourced from the real deploy script and runs in a
throwaway folder. The deployment call path is exercised through DeployHarness.
Nothing reaches a host, a service or a real deploy folder.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from deploy_harness import BASH_BIN, SCRIPT, BASH_BIN_SKIP_REASON

TIMEOUT = 60  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)


def _backup_names() -> list[str]:
    names = [f"chat.sqlite3.pre-deploy-20261101T0000{i:02d}" for i in range(10)]
    names += [f"chat.sqlite3.pre-abc123-manual-20261101T0001{i:02d}" for i in range(10, 13)]
    names += [f"chat.sqlite3.bak-20261101T0001{i:02d}" for i in range(13, 15)]
    return names


@unittest.skipIf(BASH_BIN is None, BASH_BIN_SKIP_REASON)
class ChatBackupPruneFunctionTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="chat-backup-prune-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.db = self.tmp / "chat.sqlite3"

    def _run_prune(self, created: Path | None) -> subprocess.CompletedProcess[str]:
        args = [BASH_BIN, "-c", 'source "$1"; shift; prune_chat_backups "$@"', "bash",
                SCRIPT.as_posix(), self.db.as_posix()]
        if created is not None:
            args.append(created.as_posix())
        env = {**os.environ, "PADIEM_COM2_PYTHON": Path(sys.executable).as_posix()}
        return subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, timeout=TIMEOUT, check=False)

    def _seed(self) -> list[Path]:
        names = _backup_names()
        paths = []
        for index, name in enumerate(names):
            path = self.tmp / name
            path.write_bytes(b"sqlite backup")
            stamp = 1_700_000_000 + index * 60
            os.utime(path, (stamp, stamp))
            paths.append(path)
        self.db.write_bytes(b"live database")
        for name in ("chat.sqlite3-wal", "chat.sqlite3-shm", "chat.sqlite3.lock",
                     "other.sqlite3.pre-deploy-20261101T000000",
                     "chat.sqlite3.tmp"):
            (self.tmp / name).write_bytes(b"keep")
        (self.tmp / "chat.sqlite3.pre-deploy-directory").mkdir()
        return paths

    def test_fifteen_backups_keep_the_newest_ten_and_live_files(self) -> None:
        backups = self._seed()
        # The oldest backups carry SQLite sidecars; the newest one must keep its own.
        old_sidecars = []
        for path in backups[:5]:
            for suffix in ("-shm", "-wal"):
                sidecar = path.with_name(path.name + suffix)
                sidecar.write_bytes(b"sidecar")
                old_sidecars.append(sidecar)
        kept_sidecars = [backups[-1].with_name(backups[-1].name + suffix)
                         for suffix in ("-shm", "-wal")]
        for sidecar in kept_sidecars:
            sidecar.write_bytes(b"sidecar")

        result = self._run_prune(backups[-1])
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = [line for line in result.stdout.splitlines()
                 if line.startswith("COM2_DEPLOY_CHAT_BACKUP_PRUNE=")]
        self.assertEqual(lines, ["COM2_DEPLOY_CHAT_BACKUP_PRUNE=DELETED=5 REMAINING=10"],
                         result.stdout + result.stderr)
        self.assertEqual(sorted(p.name for p in self.tmp.glob("chat.sqlite3.pre-*")
                                  if p.is_file() and not p.name.endswith(("-shm", "-wal"))),
                         sorted(p.name for p in backups[5:] if p.name.startswith("chat.sqlite3.pre-")))
        self.assertEqual(sorted(p.name for p in self.tmp.glob("chat.sqlite3.bak-*")
                                  if p.is_file() and not p.name.endswith(("-shm", "-wal"))),
                         sorted(p.name for p in backups[5:] if p.name.startswith("chat.sqlite3.bak-")))
        for sidecar in old_sidecars:
            self.assertFalse(sidecar.exists(), sidecar)
        for sidecar in kept_sidecars:
            self.assertTrue(sidecar.is_file(), sidecar)
        for name in ("chat.sqlite3", "chat.sqlite3-wal", "chat.sqlite3-shm",
                     "chat.sqlite3.lock", "other.sqlite3.pre-deploy-20261101T000000",
                     "chat.sqlite3.tmp"):
            self.assertTrue((self.tmp / name).is_file(), name)
        self.assertTrue((self.tmp / "chat.sqlite3.pre-deploy-directory").is_dir())

    def test_missing_created_backup_does_not_prune(self) -> None:
        backups = self._seed()
        result = self._run_prune(self.tmp / "chat.sqlite3.pre-deploy-missing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("COM2_DEPLOY_CHAT_BACKUP_PRUNE=SKIPPED", result.stdout)
        self.assertEqual(sum(1 for path in self.tmp.iterdir() if path.is_file()
                             and path.name.startswith(("chat.sqlite3.pre-", "chat.sqlite3.bak-"))), 15)
        self.assertTrue(self.db.is_file())
        self.assertTrue((self.tmp / "chat.sqlite3.lock").is_file())
        self.assertTrue(backups[0].is_file())

    def test_empty_created_backup_does_not_prune(self) -> None:
        backups = self._seed()
        empty = self.tmp / "chat.sqlite3.pre-deploy-empty"
        empty.write_bytes(b"")
        result = self._run_prune(empty)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("COM2_DEPLOY_CHAT_BACKUP_PRUNE=SKIPPED", result.stdout)
        self.assertEqual(sum(1 for path in self.tmp.iterdir() if path.is_file()
                             and path.name.startswith(("chat.sqlite3.pre-", "chat.sqlite3.bak-"))), 16)
        self.assertTrue(empty.exists())
        self.assertTrue(self.db.is_file())
        self.assertTrue((self.tmp / "chat.sqlite3.lock").is_file())
        self.assertTrue(backups[0].is_file())


@unittest.skipIf(BASH_BIN is None, BASH_BIN_SKIP_REASON)
class ChatBackupPruneDeployCallTest(unittest.TestCase):
    def test_pending_migration_prunes_after_creating_backup_and_logs_counts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chat-backup-prune-call-") as tmp:
            root = Path(tmp)
            ops = root / "ops"
            ops.mkdir()
            migration = ops / "apps/padiem-chat/migrations/002_new_owner.sql"
            migration.parent.mkdir(parents=True)
            migration.write_text("CREATE TABLE IF NOT EXISTS new_owner (id INTEGER);\n",
                                 encoding="utf-8")
            for args in (("init",), ("config", "user.email", "test@example.invalid"),
                         ("config", "user.name", "test"), ("add", "-A"),
                         ("commit", "-m", "migration")):
                subprocess.run(["git", "-C", str(ops), *args], check=True,
                               capture_output=True, text=True, encoding="utf-8")
            sha = subprocess.run(["git", "-C", str(ops), "rev-parse", "HEAD"], check=True,
                                 capture_output=True, text=True, encoding="utf-8").stdout.strip()
            data = root / "data"
            data.mkdir()
            db = data / "chat.sqlite3"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE padiem_local_migration_ledger "
                        "(name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            con.commit()
            con.close()
            lock = data / "chat.sqlite3.lock"
            lock.write_bytes(b"lock")
            backups = []
            for index, name in enumerate(_backup_names()):
                path = data / name
                path.write_bytes(b"old backup")
                stamp = 1_600_000_000 + index * 60
                os.utime(path, (stamp, stamp))
                backups.append(path)
            env = {**os.environ, "PADIEM_COM2_PYTHON": Path(sys.executable).as_posix()}
            command = (
                'source "$1"; shift\n'
                'chat_db=$1; chat_db_user=; python_bin=$2; git_bin=git\n'
                'ops_checkout=$3; resolved=$4\n'
                'apply_pending_chat_migrations "002_new_owner.sql"\n'
            )
            result = subprocess.run(
                [BASH_BIN, "-c", command, "bash", SCRIPT.as_posix(), db.as_posix(),
                 Path(sys.executable).as_posix(), ops.as_posix(), sha],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=env, timeout=TIMEOUT, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            lines = [line for line in result.stdout.splitlines()
                     if line.startswith("COM2_DEPLOY_CHAT_BACKUP_PRUNE=")]
            self.assertEqual(lines, ["COM2_DEPLOY_CHAT_BACKUP_PRUNE=DELETED=6 REMAINING=10"])
            remaining = [path for pattern in ("chat.sqlite3.pre-*", "chat.sqlite3.bak-*")
                         for path in sorted(data.glob(pattern)) if path.is_file()]
            self.assertEqual(len(remaining), 10, remaining)
            self.assertEqual(len(remaining) + 6, 16)
            self.assertFalse(any(path.exists() for path in backups[:6]))
            self.assertTrue(all(path.exists() for path in backups[6:]))
            self.assertTrue(any(path.name.startswith("chat.sqlite3.pre-deploy-")
                                and path.stat().st_mtime_ns > backups[-1].stat().st_mtime_ns
                                for path in remaining))
            self.assertTrue(db.is_file())
            self.assertTrue(lock.is_file())
