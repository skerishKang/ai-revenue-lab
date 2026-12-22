"""Pre-enable hardening for the COM2 cron package (offline, never installs on a host).

Pinned here:

* the data-root gate compares the two written paths as directories, so the
  host env name (/opt/padiem/chat-com2/data) and the profile name
  (/mnt/d/padiem/chat-com2, a symlink to it) are the same folder — while a
  staging path and a production path stay two different folders and are still
  refused;
* the environment's production tick period defaults to every minute and the
  expired-row purge keeps its own daily window that an install never moves;
* the service passes the start timeout the tick needs to stop starting new
  work near the limit, and the runner proves the exclusive lock to the tick;
* the installer saves the files and units it is about to overwrite under a
  dated backup folder and writes a restore script whose run puts them back.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
PY = sys.executable
SCHEDULE = "*-*-* *:*:00"


def load_gate():
    spec = importlib.util.spec_from_file_location("check_config_cron_gate", HERE / "check_config_cron.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def find_bash():
    for candidate in ("bash", "C:/Program Files/Git/bin/bash.exe", "C:/Program Files/Git/usr/bin/bash.exe"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


BASH = find_bash()


def _env(data_root, *, profile="production", **overrides):
    base = {
        "CRON_PROFILE": profile,
        "PADIEM_CHAT_CPYTHON_HOST": "1",
        "PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED": "true",
        "PADIEM_CHAT_LOCAL_DATA_DIR": str(data_root),
        "PADIEM_CHAT_PUBLIC_BASE_URL": "https://chat.padiem.net",
        "PADIEM_CHAT_SESSION_SECRET": "x" * 40,
        "PC_QUEUE_ORIGIN": "http://127.0.0.1:8797",
        "CRON_EXPECTED_DATA_ROOT": str(data_root),
        "CRON_EXPECTED_QUEUE_ORIGIN": "http://127.0.0.1:8797",
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN": "https://identity.example",
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET": "i" * 40,
        "PADIEM_CHAT_LOCAL_P01_ENGINE_ORIGIN": "http://127.0.0.1:8798",
        "PADIEM_CHAT_LOCAL_P01_CALLER_ID": "caller_test",
        "PADIEM_CHAT_LOCAL_P01_ENGINE_CREDENTIAL": "e" * 40,
    }
    base.update(overrides)
    return {key: value for key, value in base.items() if value is not None}


def _ready(env, roots):
    """Run the gate with both profile roots pinned to the test's folders."""
    module = load_gate()
    module.PROFILES["staging"]["data_root"] = str(roots["staging"])
    module.PROFILES["production"]["data_root"] = str(roots["production"])
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        return module.ready()
    finally:
        os.environ.clear()
        os.environ.update(saved)


class DataRootGate(unittest.TestCase):
    def _roots(self, tmp):
        real = Path(tmp) / "opt-data"
        real.mkdir()
        link = Path(tmp) / "mnt-name"
        try:
            link.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:  # pragma: no cover - host privilege
            self.skipTest(f"symlink unavailable: {exc}")
        staging = Path(tmp) / "staging-data"
        staging.mkdir()
        return {"production": link, "staging": staging}, {"real": real, "link": link, "staging": staging}

    def test_the_host_env_name_and_the_profile_symlink_are_the_same_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            roots, dirs = self._roots(tmp)
            # Host env names the real folder; the profile names the symlink.
            env = _env(
                dirs["real"], CRON_EXPECTED_DATA_ROOT=str(dirs["real"]),
            )
            self.assertEqual(_ready(env, roots), (True, "ready"))
            # And the other way round: env on the symlink, unit on the real one.
            env = _env(dirs["link"], CRON_EXPECTED_DATA_ROOT=str(dirs["real"]))
            self.assertEqual(_ready(env, roots), (True, "ready"))

    def test_a_staging_data_root_in_a_production_config_is_still_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            roots, dirs = self._roots(tmp)
            env = _env(dirs["staging"], CRON_EXPECTED_DATA_ROOT=str(dirs["staging"]))
            self.assertEqual(_ready(env, roots), (False, "data_root_mismatch"))
            # The unit's own expected root is compared the same way.
            env = _env(
                dirs["real"], CRON_EXPECTED_DATA_ROOT=str(dirs["staging"]),
            )
            self.assertEqual(_ready(env, roots), (False, "unit_data_root_mismatch"))

    def test_a_production_data_root_in_a_staging_config_is_still_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            roots, dirs = self._roots(tmp)
            env = _env(
                dirs["real"], profile="staging",
                PADIEM_CHAT_PUBLIC_BASE_URL="https://chat-com2-staging.padiem.net",
                PC_QUEUE_ORIGIN="http://127.0.0.1:8830",
                CRON_EXPECTED_QUEUE_ORIGIN="http://127.0.0.1:8830",
                CRON_EXPECTED_DATA_ROOT=str(dirs["real"]),
            )
            self.assertEqual(_ready(env, roots), (False, "data_root_mismatch"))

    def test_an_absent_directory_is_unusable_not_a_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "not-there"
            roots = {"staging": Path(tmp) / "s", "production": missing}
            env = _env(missing, CRON_EXPECTED_DATA_ROOT=str(missing))
            self.assertEqual(_ready(env, roots), (False, "data_root_unusable"))


class CronPackageShape(unittest.TestCase):
    def _profile(self, name):
        text = (HERE / "profiles" / f"{name}.conf").read_text(encoding="utf-8")
        values = {}
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip("'")
        return values

    def test_production_defaults_to_a_per_minute_tick_and_keeps_the_purge_window(self):
        production = self._profile("production")
        self.assertEqual(production["CRON_SCHEDULE"], "*-*-* *:*:00")
        # The purge timer is installed and running on the host: its window is
        # not the tick's and an install must not move it.
        self.assertEqual(production["PURGE_CRON_SCHEDULE"], "*-*-* 18:00:00")
        self.assertNotEqual(production["CRON_SCHEDULE"], production["PURGE_CRON_SCHEDULE"])
        staging = self._profile("staging")
        self.assertEqual(staging["PURGE_CRON_SCHEDULE"], "*-*-* 18:00:00")

    def test_the_service_passes_the_start_timeout_and_the_runner_proves_the_lock(self):
        service = (HERE / "padiem-chat-cron.service.template").read_text(encoding="utf-8")
        self.assertIn("Environment=CRON_START_TIMEOUT=@START_TIMEOUT@", service)
        runner = (HERE / "run-cron.sh").read_text(encoding="utf-8")
        self.assertIn("CHAT_CRON_LOCK_HELD=1", runner)
        # The tick only sees the lock proof after the exclusive lock was taken.
        self.assertLess(runner.index("flock -n 9"), runner.index("CHAT_CRON_LOCK_HELD=1"))


@unittest.skipIf(BASH is None, "bash is required for the installer checks")
class InstallerBackupAndPurgeGuard(unittest.TestCase):
    def _run(self, arguments, cwd):
        return subprocess.run(
            [BASH, str(HERE / "install-cron.sh"), *arguments],
            cwd=str(cwd), text=True, capture_output=True, encoding="utf-8", errors="replace",
        )

    def _layout(self, tmp):
        root = Path(tmp)
        units = root / "units"
        app = root / "app"
        backups = root / "backups"
        units.mkdir()
        app.mkdir()
        return units, app, backups

    def _seed_old_install(self, units, app):
        (units / "padiem-chat-cron-com2.timer").write_text(
            "[Timer]\nOnCalendar=*-*-* 18:00:00\n", encoding="utf-8",
        )
        (units / "padiem-chat-expired-purge-com2.timer").write_text(
            "[Timer]\nOnCalendar=*-*-* 18:00:00\n", encoding="utf-8",
        )
        (app / "run-cron.sh").write_text("#!/usr/bin/env bash\n# old runner\n", encoding="utf-8")
        (app / "README-cron.md").write_text("old readme\n", encoding="utf-8")

    def test_install_backs_up_what_it_overwrites_and_writes_a_restore_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            units, app, backups = self._layout(tmp)
            self._seed_old_install(units, app)
            old_runner = (app / "run-cron.sh").read_bytes()
            result = self._run([
                "--profile", "production", "--schedule", SCHEDULE,
                "--render-dir", str(units), "--app-root", str(app),
                "--backup-root", str(backups), "--apply",
            ], tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("CRON_INSTALL=APPLIED", result.stdout)
            self.assertIn("START_SERVICE=NO", result.stdout)
            self.assertIn("ENABLE_SERVICE=NO", result.stdout)
            backup_line = next(
                line for line in result.stdout.splitlines() if line.startswith("CRON_BACKUP_DIR=")
            )
            backup_dir = Path(backup_line.split("=", 1)[1])
            self.assertTrue(backup_dir.is_dir())
            self.assertTrue((backup_dir / "restore.sh").is_file())
            self.assertIn("CRON_ROLLBACK_COMMAND=sudo bash", result.stdout)
            manifest = (backup_dir / "manifest.tsv").read_text(encoding="utf-8").splitlines()
            actions = {line.split("\t")[0] for line in manifest}
            self.assertEqual(actions, {"RESTORE", "REMOVE"})
            # The overwritten runner is saved byte for byte; the new one is live.
            saved = [p for p in (backup_dir / "files").iterdir() if p.name.endswith("-run-cron.sh")]
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].read_bytes(), old_runner)
            self.assertNotEqual((app / "run-cron.sh").read_bytes(), old_runner)
            # The tick timer got the per-minute default; the purge timer kept its window.
            self.assertIn(
                "OnCalendar=*-*-* *:*:00",
                (units / "padiem-chat-cron-com2.timer").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "OnCalendar=*-*-* 18:00:00",
                (units / "padiem-chat-expired-purge-com2.timer").read_text(encoding="utf-8"),
            )

            # The restore script puts every saved file back and removes what was new.
            restore = subprocess.run(
                [BASH, str(backup_dir / "restore.sh")],
                cwd=tmp, text=True, capture_output=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(restore.returncode, 0, restore.stderr)
            self.assertEqual((app / "run-cron.sh").read_bytes(), old_runner)
            self.assertFalse((app / "status-cron.sh").exists())
            self.assertFalse((units / "padiem-chat-cron-com2.service").exists())
            self.assertIn(
                "OnCalendar=*-*-* 18:00:00",
                (units / "padiem-chat-cron-com2.timer").read_text(encoding="utf-8"),
            )

    def test_installer_refuses_to_move_an_existing_purge_timer_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            units, app, backups = self._layout(tmp)
            self._seed_old_install(units, app)
            before = (units / "padiem-chat-expired-purge-com2.timer").read_text(encoding="utf-8")
            result = self._run([
                "--profile", "production", "--schedule", SCHEDULE,
                "--purge-schedule", "*-*-* 12:00:00",
                "--render-dir", str(units), "--app-root", str(app),
                "--backup-root", str(backups), "--apply",
            ], tmp)
            self.assertEqual(result.returncode, 2)
            self.assertIn("reason=PURGE_SCHEDULE_WOULD_CHANGE", result.stderr)
            self.assertNotIn("CRON_INSTALL=APPLIED", result.stdout)
            self.assertEqual(
                (units / "padiem-chat-expired-purge-com2.timer").read_text(encoding="utf-8"), before,
            )
            self.assertFalse(backups.exists() and any(backups.iterdir()))

    def test_installer_accepts_the_installed_purge_window_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            units, app, backups = self._layout(tmp)
            self._seed_old_install(units, app)
            result = self._run([
                "--profile", "production", "--schedule", SCHEDULE,
                "--render-dir", str(units), "--app-root", str(app),
                "--backup-root", str(backups), "--apply",
            ], tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("CRON_INSTALL=APPLIED", result.stdout)
            self.assertIn(
                "OnCalendar=*-*-* 18:00:00",
                (units / "padiem-chat-expired-purge-com2.timer").read_text(encoding="utf-8"),
            )

    def test_dry_run_writes_nothing_and_creates_no_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            units, app, backups = self._layout(tmp)
            result = self._run([
                "--profile", "production", "--schedule", SCHEDULE,
                "--render-dir", str(units), "--app-root", str(app),
                "--backup-root", str(backups),
            ], tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("CRON_INSTALL=DRY_RUN", result.stdout)
            self.assertFalse(backups.exists())
            self.assertEqual(list(units.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
