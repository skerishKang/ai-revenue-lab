"""#9378 (A) — the `file` kind: the newest `lovetree-*.dump`, carried as it is.

The dump is never opened. Upload encrypts the bytes the same way the SQLite kinds do
(the AAD binds service and backup id) and reads them back. Restore checks the stored
hash, decrypts, and checks the recorded plaintext hash, with no SQLite step. Rehearsal
proves the restored file has the source's SHA-256 and, when `pg_restore` is on PATH,
that `pg_restore --list` reads the archive back to at least one entry.

Local double only (OFFSITE_R2_DIR): no network, no database, no production path.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "offsite.py"
SPEC = importlib.util.spec_from_file_location("offsite_backup_file_kind", TOOL)
offsite = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(offsite)

SERVICE = "lovetree-db"
SECRET_KEY_HEX = "ab" * 32
SUNDAY = datetime(2026, 11, 1, 5, 10, tzinfo=timezone.utc)   # a Sunday
MONDAY = datetime(2026, 11, 2, 5, 10, tzinfo=timezone.utc)
#: Not an SQLite file and not a valid archive: nothing on the file path may open it.
DUMP_BYTES = b"PGDMP-opaque-archive\x00" + bytes(range(256)) * 4
DUMP_NAME = "lovetree-20261102.dump"
DAILY = f"offsite/v1/{SERVICE}/daily"
WEEKLY = f"offsite/v1/{SERVICE}/weekly"


def _write_dump(folder: Path, name: str, body: bytes = DUMP_BYTES, *, age_hours: float = 1.0) -> Path:
    path = folder / name
    path.write_bytes(body)
    stamp = time.time() - age_hours * 3600
    os.utime(path, (stamp, stamp))
    return path


def _fake_pg_restore(*, returncode: int = 0, stdout: str = ""):
    calls: list[list[str]] = []

    def run(argv, **_kwargs):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr="")

    return run, calls


@contextlib.contextmanager
def _pg_restore_on_path(run):
    """Pretend pg_restore is installed and answer its calls from `run`."""
    with mock.patch.object(offsite.shutil, "which", lambda name: "/usr/bin/pg_restore"), \
            mock.patch.object(offsite.subprocess, "run", run):
        yield


class _Fixture(unittest.TestCase):
    """A host-shaped environment in which only the file kind is present."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.r2 = self.root / "r2"
        self.folder = self.root / "lovetree-daily"
        self.folder.mkdir()
        self.units = self.root / "units"
        self.units.mkdir()
        key = self.root / "offsite.key"
        key.write_text(SECRET_KEY_HEX, encoding="utf-8")
        os.chmod(key, 0o600)
        self.env = {
            "OFFSITE_R2_DIR": str(self.r2),
            "OFFSITE_STATE_DIR": str(self.root / "state"),
            "COM2_OFFSITE_KEY_FILE": str(key),
            "COM2_OFFSITE_KEY_ID": "com2-2026-11",
            "OFFSITE_LOVETREE_BACKUP_DIR": str(self.folder),
            # Every other service is pinned absent, so only the file kind is judged.
            "OFFSITE_QUEUE_BACKUP_DIR": str(self.root / "no-queue"),
            "OFFSITE_CHAT_BACKUP_DIR": str(self.root / "no-chat"),
            "OFFSITE_BROKER_BACKUP_DIR": str(self.root / "no-broker"),
            # /mnt/d resolves against the working drive on Windows, so pin the mount.
            "OFFSITE_D1_MOUNT_ROOT": str(self.root / "no-drive"),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def _upload(self, *, now=MONDAY):
        return offsite.run_upload(
            self.env, services=[SERVICE], now=now, unit_dirs=(str(self.units),)
        )

    def _object(self, key: str) -> Path:
        return self.r2 / key

    def _seed(self, key: str, body: bytes) -> None:
        path = self._object(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)


class TableRow(unittest.TestCase):
    def test_lovetree_db_is_a_file_kind_with_the_agreed_names(self):
        row = offsite.SERVICES[SERVICE]
        self.assertEqual(row.kind, "file")
        self.assertEqual(row.dir_env, "OFFSITE_LOVETREE_BACKUP_DIR")
        self.assertEqual(row.default_dir, "/opt/padiem/lovetree-api/backups/daily")
        self.assertEqual(row.pattern, "lovetree-*.dump")
        self.assertEqual(row.units, ("lovetree-api.service",))


class FileKindUpload(_Fixture):
    def test_newest_dump_is_uploaded_as_it_is_and_encrypted(self):
        _write_dump(self.folder, "lovetree-20261101.dump", b"older" * 100, age_hours=5)
        newest = _write_dump(self.folder, DUMP_NAME, age_hours=1)
        rows = self._upload()
        self.assertEqual(rows[0]["status"], offsite.STATUS_OK)
        self.assertEqual(rows[0]["source_file"], newest.name)
        self.assertEqual(rows[0]["backup_id"], "20261102")
        stored = self._object(f"{DAILY}/20261102.cbe1").read_bytes()
        self.assertTrue(stored.startswith(b"PADIEM-CBE1\n"))
        self.assertNotIn(DUMP_BYTES[:64], stored)
        manifest = json.loads(self._object(f"{DAILY}/20261102.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["source_file"], newest.name)
        self.assertEqual(manifest["plaintext_sha256"], offsite._sha256(DUMP_BYTES))
        self.assertEqual(manifest["key_id"], "com2-2026-11")

    def test_the_envelope_is_bound_to_the_service_and_the_backup_id(self):
        _write_dump(self.folder, DUMP_NAME)
        self._upload()
        stored = self._object(f"{DAILY}/20261102.cbe1").read_bytes()
        crypto = offsite._load_crypto()
        key, key_id = offsite.load_key(self.env, crypto)
        plaintext, _used = crypto.decrypt_payload(
            stored, key, SERVICE, "20261102", expected_key_id=key_id
        )
        self.assertEqual(plaintext, DUMP_BYTES)
        for service, backup_id in (("chat", "20261102"), (SERVICE, "20261103")):
            with self.assertRaises(crypto.OpsError):
                crypto.decrypt_payload(stored, key, service, backup_id, expected_key_id=key_id)

    def test_a_stored_copy_that_reads_back_wrong_fails_the_run(self):
        _write_dump(self.folder, DUMP_NAME)
        store = offsite.FileSystemR2(self.r2)
        store.corrupt_on_read(f"{DAILY}/20261102.cbe1")
        with mock.patch.object(offsite, "_store_from_env", lambda env: store):
            with self.assertRaises(offsite.OffsiteError) as caught:
                self._upload()
        self.assertEqual(str(caught.exception), "verify_mismatch_payload")

    def test_sunday_copy_and_retention_keep_seven_daily_and_four_weekly(self):
        for index in range(9):
            for suffix in ("cbe1", "json"):
                self._seed(f"{DAILY}/202601{index:02d}.{suffix}", b"x" * 8)
        for index in range(5):
            for suffix in ("cbe1", "json"):
                self._seed(f"{WEEKLY}/2026-W{index:02d}.{suffix}", b"y" * 8)
        _write_dump(self.folder, "lovetree-20261101.dump")
        self._upload(now=SUNDAY)
        daily = sorted(p.name for p in (self.r2 / DAILY).glob("*.cbe1"))
        weekly = sorted(p.name for p in (self.r2 / WEEKLY).glob("*.cbe1"))
        self.assertEqual(len(daily), 7)
        self.assertEqual(len(weekly), 4)
        self.assertIn("2026-W44.cbe1", weekly)
        self.assertEqual(len(list((self.r2 / DAILY).glob("*.json"))), 7)


class FileKindRestore(_Fixture):
    def setUp(self):
        super().setUp()
        _write_dump(self.folder, DUMP_NAME)
        self._upload()

    def _restore(self, **overrides):
        options = {
            "service": SERVICE, "backup_id": "20261102", "weekly_week": None,
            "target": None, "replace": False,
        }
        options.update(overrides)
        return offsite.restore_generation(self.env, **options)

    def test_restore_returns_the_exact_bytes_and_runs_no_sqlite_check(self):
        # DUMP_BYTES is not a database: any SQLite step on this path would raise.
        target = self.root / "restored.dump"
        result = self._restore(target=target, replace=True)
        self.assertEqual(target.read_bytes(), DUMP_BYTES)
        self.assertTrue(result["replaced"])
        self.assertEqual(result["check"], "sha256")
        self.assertNotIn("tables", result)
        self.assertEqual(Path(result["staged"]).read_bytes(), DUMP_BYTES)

    def test_without_replace_the_target_is_left_alone(self):
        target = self.root / "live.dump"
        target.write_bytes(b"live copy")
        result = self._restore(target=target, replace=False)
        self.assertFalse(result["replaced"])
        self.assertEqual(target.read_bytes(), b"live copy")

    def test_replace_keeps_the_previous_file_beside_the_target(self):
        target = self.root / "live.dump"
        target.write_bytes(b"live copy")
        self._restore(target=target, replace=True)
        self.assertEqual(target.read_bytes(), DUMP_BYTES)
        kept = list(self.root.glob("live.dump.pre-restore-*"))
        self.assertEqual([path.read_bytes() for path in kept], [b"live copy"])

    def test_a_tampered_stored_copy_is_refused_before_decryption(self):
        payload = self._object(f"{DAILY}/20261102.cbe1")
        tampered = bytearray(payload.read_bytes())
        tampered[-1] ^= 0xFF
        payload.write_bytes(bytes(tampered))
        with self.assertRaises(offsite.OffsiteError) as caught:
            self._restore()
        self.assertEqual(str(caught.exception), "restore_hash_mismatch")

    def test_the_recorded_plaintext_hash_must_match_what_decrypts(self):
        manifest_path = self._object(f"{DAILY}/20261102.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["plaintext_sha256"] = "0" * 64
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(offsite.OffsiteError) as caught:
            self._restore()
        self.assertEqual(str(caught.exception), "restore_plaintext_mismatch")

    def test_cli_restore_line_says_the_check_was_sha256(self):
        target = self.root / "restored.dump"
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env), contextlib.redirect_stdout(out):
            code = offsite.main([
                "restore", "--service", SERVICE, "--date", "20261102",
                "--target", str(target), "--replace",
            ])
        self.assertEqual(code, 0)
        line = out.getvalue().strip()
        self.assertTrue(line.startswith("OFFSITE_RESTORE=PASS service=lovetree-db backup=20261102"), line)
        self.assertIn("check=sha256", line)
        self.assertNotIn("tables=", line)
        self.assertEqual(target.read_bytes(), DUMP_BYTES)


class FileKindRehearsal(_Fixture):
    def setUp(self):
        super().setUp()
        _write_dump(self.folder, DUMP_NAME)

    def _rehearse(self):
        return offsite.rehearse(self.env, service=SERVICE, now=MONDAY)

    def test_sha256_matches_and_pg_restore_is_recorded_as_skipped_when_absent(self):
        with mock.patch.object(offsite.shutil, "which", lambda name: None):
            result = self._rehearse()
        self.assertEqual(result["sha256"], offsite._sha256(DUMP_BYTES))
        self.assertEqual(result["dump_list"], "SKIPPED")
        self.assertEqual(Path(result["staged"]).read_bytes(), DUMP_BYTES)

    def test_a_restored_file_with_other_bytes_is_a_sha_mismatch(self):
        real_restore = offsite.restore_generation

        def restore_then_tamper(*args, **kwargs):
            result = real_restore(*args, **kwargs)
            Path(result["staged"]).write_bytes(DUMP_BYTES[:-1] + b"!")
            return result

        with mock.patch.object(offsite, "restore_generation", restore_then_tamper):
            with self.assertRaises(offsite.OffsiteError) as caught:
                self._rehearse()
        self.assertEqual(str(caught.exception), "rehearse_source_sha_mismatch")

    def test_pg_restore_list_must_exit_zero(self):
        run, _calls = _fake_pg_restore(returncode=1, stdout="")
        with _pg_restore_on_path(run):
            with self.assertRaises(offsite.OffsiteError) as caught:
                self._rehearse()
        self.assertEqual(str(caught.exception), "dump_list_exit_1")

    def test_pg_restore_list_must_name_at_least_one_entry(self):
        run, _calls = _fake_pg_restore(stdout="; Archive created\n; TOC Entries: 0\n")
        with _pg_restore_on_path(run):
            with self.assertRaises(offsite.OffsiteError) as caught:
                self._rehearse()
        self.assertEqual(str(caught.exception), "dump_list_empty")

    def test_pg_restore_entries_are_counted_and_recorded(self):
        listing = (
            "; Archive created at 2026-11-02 05:10:00 UTC\n"
            ";\n"
            "; Selected TOC Entries:\n"
            ";\n"
            "2; 1259 16386 TABLE public users lovetree\n"
            "3; 0 16386 TABLE DATA public users lovetree\n"
        )
        run, calls = _fake_pg_restore(stdout=listing)
        with _pg_restore_on_path(run):
            result = self._rehearse()
        self.assertEqual(result["dump_list"], "PASS")
        self.assertEqual(result["dump_items"], 2)
        self.assertEqual(calls, [["/usr/bin/pg_restore", "--list", result["staged"]]])

    def test_cli_rehearsal_line_says_what_was_proved(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(offsite.shutil, "which", lambda name: None), \
                contextlib.redirect_stdout(out):
            code = offsite.main(["rehearse", "--service", SERVICE])
        self.assertEqual(code, 0)
        line = out.getvalue().strip().splitlines()[-1]
        self.assertTrue(line.startswith("OFFSITE_REHEARSAL=PASS service=lovetree-db"), line)
        self.assertIn("sha256=" + offsite._sha256(DUMP_BYTES), line)
        self.assertIn("DUMP_LIST=SKIPPED", line)


class FileKindStatus(_Fixture):
    def test_no_folder_and_no_unit_is_not_installed_not_a_failure(self):
        self.env["OFFSITE_LOVETREE_BACKUP_DIR"] = str(self.root / "no-lovetree")
        rows = self._upload()
        self.assertEqual(rows[0]["status"], offsite.STATUS_NOT_INSTALLED)
        self.assertEqual(rows[0]["reason"], "unit_and_path_absent")
        self.assertNotIn(SERVICE, offsite.run_outcome(rows)["failed"])

    def test_an_installed_unit_with_no_folder_must_have_a_dump(self):
        self.env["OFFSITE_LOVETREE_BACKUP_DIR"] = str(self.root / "no-lovetree")
        (self.units / "lovetree-api.service").write_text("[Unit]\n", encoding="utf-8")
        rows = self._upload()
        self.assertEqual(rows[0]["status"], offsite.STATUS_FAIL)
        self.assertTrue(rows[0]["reason"].startswith("backup_missing"))
        self.assertEqual(offsite.run_outcome(rows)["failed"], [SERVICE])

    def test_an_installed_folder_with_no_dump_is_a_failure(self):
        rows = self._upload()
        self.assertEqual(rows[0]["status"], offsite.STATUS_FAIL)
        self.assertTrue(rows[0]["reason"].startswith("backup_missing"))
        self.assertEqual(offsite.run_outcome(rows)["status"], "FAIL")

    def test_a_dump_older_than_26_hours_is_a_failure_and_uploads_nothing(self):
        _write_dump(self.folder, DUMP_NAME, age_hours=27)
        rows = self._upload()
        self.assertEqual(rows[0]["status"], offsite.STATUS_FAIL)
        self.assertEqual(rows[0]["reason"], "backup_stale")
        self.assertEqual(offsite.run_outcome(rows)["status"], "FAIL")
        self.assertFalse(self.r2.exists() and any(self.r2.rglob("*.cbe1")))

    def test_a_dump_25_hours_old_is_still_fresh(self):
        _write_dump(self.folder, DUMP_NAME, age_hours=25)
        rows = self._upload()
        self.assertEqual(rows[0]["status"], offsite.STATUS_OK)

    def test_only_dump_files_are_candidates(self):
        _write_dump(self.folder, "lovetree-20261102.log", b"log", age_hours=0.1)
        (self.folder / "lovetree-20261103.dump").mkdir()  # a directory is not a dump
        dump = _write_dump(self.folder, "lovetree-20261101.dump", age_hours=3)
        rows = self._upload()
        self.assertEqual(rows[0]["status"], offsite.STATUS_OK)
        self.assertEqual(rows[0]["source_file"], dump.name)


if __name__ == "__main__":
    unittest.main()
