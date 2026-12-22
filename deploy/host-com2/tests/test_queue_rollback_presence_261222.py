"""12-22 06:44 incident: a queue release that could not import took the PC lane down.

What went wrong and what each case pins (all offline: the real deploy_from_main.sh
against the deploy harness's throwaway repository and recording fakes):

A. the import proof read queue.env AFTER setting PYTHONPATH, and the host's
   queue.env carries PYTHONPATH=<queue root> — so it imported the running (old)
   code and always passed. A new tree that cannot import must stop the deploy
   before the live queue is stopped, with the old queue still running.
B. the presence check read the Chat database, whose table of the same name is
   empty, so it always ended "unverifiable". The beat lives in the queue database.
C. a missing beat was written as ROLLBACK_FAILED and rolled a healthy queue
   back. It is a failed check: no rollback, queue:PASS, queue_presence:FAIL, and
   the run stops before every later step.
D. the p01 rollback took the newest snapshot on disk, which may be an older
   run's. Only this run's snapshot may be used.
plus the rollback links: the queue's shared-module links go back with its code.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import os
import sqlite3
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_SPEC = importlib.util.spec_from_file_location("_harness_for_261222", HERE / "test_deploy_from_main.py")
_HARNESS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_HARNESS)

QUEUE_UNIT = "padiem-mesh-queue.service"
DEVICE_ID = "pc-device-id-must-not-print-261222"

# The new queue tree cannot import (06:44); the old one imports the shared app.
_HARNESS.CHANGES["queue_import_error_261222"] = (
    "apps/padiem-mesh-queue/service.py",
    "import app.chat_marker\nimport padiem_missing_module_261222\n",
)
_HARNESS.CHANGES["queue_imports_ok_261222"] = (
    "apps/padiem-mesh-queue/service.py",
    "import app.chat_marker\nQUEUE = 2\n",
)
QUEUE_SERVICE_V1 = "import app.chat_marker\nQUEUE = 1  # the running release\n"


def _stamp(seconds_from_now: float) -> str:
    moment = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds_from_now)
    return moment.isoformat().replace("+00:00", "Z")


def _summary(stdout: str) -> str:
    lines = [line for line in stdout.splitlines() if line.startswith("COM2_DEPLOY_SUMMARY=")]
    if not lines:
        raise AssertionError("no summary line:\n" + stdout)
    return lines[-1]


class _QueueHost(_HARNESS.DeployHarness):
    """An installed queue the way install.sh leaves one: venv, queue.env with the
    live PYTHONPATH line, its own database, and links into a release root."""

    def setUp(self) -> None:
        super().setUp()
        self.env["TMPDIR"] = str(self.tmp / "tmpdir")
        (self.tmp / "tmpdir").mkdir()
        self.env["PADIEM_COM2_QUEUE_PRESENCE_WAIT"] = "3"
        self.env["PADIEM_COM2_QUEUE_PRESENCE_POLL"] = "1"
        self.queue_db = self.tmp / "queue-data" / "queue.sqlite3"
        self.queue_db.parent.mkdir()

    # --- the installed queue ------------------------------------------------

    def _install_queue(self, *, venv: bool, db_path: str | None = None) -> None:
        # The release the live queue links into today (its old shared modules).
        old_root = self.tmp / "old-release"
        (old_root / "apps/padiem-chat/app").mkdir(parents=True)
        (old_root / "apps/padiem-chat/app/__init__.py").write_text("", encoding="utf-8")
        (old_root / "apps/padiem-chat/app/chat_marker.py").write_text("CHAT = 1\n", encoding="utf-8")
        for rel in ("packages/padiem-ai-core/padiem_ai_core",
                    "packages/padiem-control-plane/padiem_control_plane"):
            (old_root / rel).mkdir(parents=True)
            (old_root / rel / "__init__.py").write_text("", encoding="utf-8")
        (self.queue / "app").symlink_to(old_root / "apps/padiem-chat/app")
        (self.queue / "padiem_ai_core").symlink_to(old_root / "packages/padiem-ai-core/padiem_ai_core")
        (self.queue / "padiem_control_plane").symlink_to(
            old_root / "packages/padiem-control-plane/padiem_control_plane")
        (self.queue / "service.py").write_text(QUEUE_SERVICE_V1, encoding="utf-8")
        if venv:
            (self.queue / "venv/bin").mkdir(parents=True)
            (self.queue / "venv/bin/python").symlink_to(Path(sys.executable).resolve())
        db = db_path if db_path is not None else str(self.queue_db)
        # The exact shape apps/padiem-mesh-queue/deploy/install.sh writes.
        (self.queue / "queue.env").write_text(
            f"MESH_QUEUE_DB_PATH={db}\n"
            "MESH_QUEUE_EXECUTION_MODE=mesh\n"
            f"PYTHONPATH={self.queue}\n"
            f"PATH={self.queue}/venv/bin:/usr/local/bin:/usr/bin:/bin\n",
            encoding="utf-8",
        )

    def _queue_beat(self, seconds_from_now: float | None) -> None:
        con = sqlite3.connect(self.queue_db)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS mesh_device_presence ("
                "device_id TEXT PRIMARY KEY, connected INTEGER NOT NULL, "
                "received_at TEXT NOT NULL, credential_generation INTEGER NOT NULL, "
                "source TEXT NOT NULL DEFAULT 'broker')")
            if seconds_from_now is not None:
                con.execute(
                    "INSERT OR REPLACE INTO mesh_device_presence VALUES (?, 1, ?, 1, 'broker')",
                    (DEVICE_ID, _stamp(seconds_from_now)))
            con.commit()
        finally:
            con.close()

    def _beat_when_the_queue_starts(self) -> None:
        """The started queue receives a PC beat (written by the fake systemctl)."""
        script = (
            f'"{Path(sys.executable).as_posix()}" - <<\'PY\'\n'
            "import datetime as dt, sqlite3\n"
            f"con = sqlite3.connect({str(self.queue_db)!r})\n"
            "stamp = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=1))"
            ".isoformat().replace('+00:00', 'Z')\n"
            "con.execute(\"UPDATE mesh_device_presence SET received_at=?\", (stamp,))\n"
            "con.commit()\n"
            "PY\n")
        (self.fakes / f"on_start_{QUEUE_UNIT}").write_text(script, encoding="utf-8")

    def _chat_table_is_empty(self) -> None:
        con = sqlite3.connect(self.db)
        try:
            rows = con.execute("SELECT COUNT(*) FROM mesh_device_presence").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(rows, 0)

    def _assert_no_device_id(self, result) -> None:
        self.assertNotIn(DEVICE_ID, result.stdout + result.stderr)


# --- A: the import proof ------------------------------------------------------

class ImportProofStopsABrokenTreeTest(_QueueHost):
    scenario = "queue_import_error_261222"

    def test_a_new_tree_that_cannot_import_never_stops_the_old_queue(self) -> None:
        self._install_queue(venv=True)
        result = self._run_apply()
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertIn("COM2_DEPLOY_QUEUE_IMPORT_PROOF=FAIL", out)
        self.assertIn("COM2_DEPLOY_QUEUE_PRECHECK=FAILED SERVICE_UNTOUCHED=YES", out)
        self.assertIn("queue:PREPARE_FAILED", _summary(out))
        # The old queue is still the one running, on its old code and links.
        self.assertNotIn(f"systemctl stop {QUEUE_UNIT}", self._calls())
        self.assertEqual(self._started(QUEUE_UNIT), 0, self._calls())
        self.assertEqual((self.queue / "service.py").read_text(encoding="utf-8"), QUEUE_SERVICE_V1)
        self.assertEqual((self.queue / "app").resolve(),
                         (self.tmp / "old-release/apps/padiem-chat/app").resolve())
        # The traceback names the missing module: the NEW tree was imported.
        self.assertIn("padiem_missing_module_261222", result.stderr)
        # Only the throwaway tree was written, and it is gone.
        self.assertEqual(list((self.tmp / "tmpdir").iterdir()), [])
        self.assertFalse((self.queue / "__pycache__").exists())
        self.assertEqual((self.queue / "queue.env").read_text(encoding="utf-8").count("PYTHONPATH="), 1)


class ImportProofPassesAGoodTreeTest(_QueueHost):
    scenario = "queue_imports_ok_261222"

    def test_a_new_tree_that_imports_is_proven_from_the_throwaway_tree(self) -> None:
        self._install_queue(venv=True)
        result = self._run_apply()
        out = result.stdout
        self.assertIn("COM2_DEPLOY_QUEUE_IMPORT_PROOF=PASS", out, out + result.stderr)
        self.assertIn("COM2_DEPLOY_QUEUE_PRECHECK=PASS", out)
        self.assertIn("queue:PASS", _summary(out))
        self.assertEqual(list((self.tmp / "tmpdir").iterdir()), [])
        # Forward deploy: the links follow the new release.
        self.assertEqual((self.queue / "app").resolve(),
                         (self._stage() / "apps/padiem-chat/app").resolve())


_HARNESS.CHANGES["queue_needs_account_261222"] = (
    "apps/padiem-mesh-queue/service.py",
    "import os\nimport app.chat_marker\n"
    "if os.geteuid() == 0:\n    raise RuntimeError('imported as root')\n",
)


@unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "needs root to change account")
class ImportProofRunsAsTheServiceAccountTest(_QueueHost):
    scenario = "queue_needs_account_261222"

    def test_the_import_does_not_run_as_root(self) -> None:
        self._install_queue(venv=True)
        # The account must reach the staged release, as it does on the host.
        self.tmp.chmod(0o755)
        self.env["PADIEM_COM2_MESH_QUEUE_USER"] = "nobody"
        result = self._run_apply()
        self.assertIn("COM2_DEPLOY_QUEUE_IMPORT_PROOF=PASS", result.stdout, result.stdout + result.stderr)
        self.assertIn("ACCOUNT=nobody", result.stdout)


# --- rollback links -------------------------------------------------------------

class QueueRollbackLinksTest(_QueueHost):
    scenario = "queue_imports_ok_261222"

    def _break_the_new_queue(self) -> None:
        (self.fakes / "queue_health_output").write_text(
            "MESH_QUEUE_HEALTH=UNREACHABLE curl=7\n", encoding="utf-8")

    def test_the_rollback_puts_all_three_links_back_with_the_code(self) -> None:
        self._break_the_new_queue()
        result = self._run_apply()
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertIn("queue:ROLLBACK ", _summary(out))
        for link, rel in (("app", "apps/padiem-chat/app"),
                          ("padiem_ai_core", "packages/padiem-ai-core/padiem_ai_core"),
                          ("padiem_control_plane",
                           "packages/padiem-control-plane/padiem_control_plane")):
            target = (self.queue / link).resolve()
            with self.subTest(link=link):
                self.assertNotEqual(target, (self._stage() / rel).resolve())
                self.assertIn(self.first, target.as_posix())
                self.assertTrue(target.as_posix().endswith(rel), target)

    def _old_source_vanishes(self, what: str) -> None:
        # Runs inside the queue leg, after the forward staging: the previous
        # release trees go away before the rollback looks for them.
        hook = (
            "for root in " + (self.tmp / "releases/previous").as_posix() + "/* "
            + (self.tmp / "releases/src").as_posix() + "/*; do\n"
            f'  [[ $(basename "$root") == {self.first} ]] || continue\n'
            f'  rm -rf "$root/{what}"\n'
            "done\n")
        (self.fakes / "hook_mesh-queue-backup").write_text(hook, encoding="utf-8")

    def test_no_old_source_is_a_failed_rollback_and_stops(self) -> None:
        self._break_the_new_queue()
        self._old_source_vanishes("apps/padiem-mesh-queue")
        result = self._run_apply()
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertIn("queue:ROLLBACK_FAILED", _summary(out))
        self.assertIn("halt:queue", _summary(out))
        self.assertIn("COM2_DEPLOY_QUEUE_ROLLBACK=NO_PREVIOUS_SOURCE", out)

    def test_an_old_tree_without_its_shared_modules_is_a_failed_rollback(self) -> None:
        self._break_the_new_queue()
        self._old_source_vanishes("apps/padiem-chat/app")
        result = self._run_apply()
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertIn("queue:ROLLBACK_FAILED", _summary(out))
        self.assertIn("COM2_DEPLOY_QUEUE_ROLLBACK=PREVIOUS_TREE_INCOMPLETE", out)


# --- B and C: the presence beat -------------------------------------------------

class QueuePresenceTest(_QueueHost):
    scenario = "queue_imports_ok_261222"

    def setUp(self) -> None:
        super().setUp()
        # No venv: the import proof reports SKIPPED and only the beat is judged.
        self._install_queue(venv=False)

    def _assert_stopped_without_rollback(self, result, reason: str) -> None:
        out = result.stdout
        summary = _summary(out)
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertIn("queue:PASS", summary)
        self.assertIn("queue_presence:FAIL", summary)
        self.assertIn("halt:queue", summary)
        self.assertIn(f"COM2_DEPLOY_QUEUE_PRESENCE=FAIL reason={reason}", out)
        self.assertNotIn("ROLLBACK_FAILED", out)
        self.assertNotIn("ROLLBACK=", out)
        # No rollback: one start, the new code stays.
        self.assertEqual(self._started(QUEUE_UNIT), 1, self._calls())
        self.assertEqual((self.queue / "service.py").read_text(encoding="utf-8"),
                         "import app.chat_marker\nQUEUE = 2\n")
        # Nothing after the check ran.
        self.assertIn("tools_serialization:SKIP", summary)
        self.assertIn(" ai:SKIP", summary)
        self.assertIn("COM2_DEPLOY_HALT=queue result=PASS stage=presence", out)
        self._assert_no_device_id(result)

    def test_a_beat_in_the_queue_database_passes_while_the_chat_table_is_empty(self) -> None:
        self._queue_beat(-30)
        self._beat_when_the_queue_starts()
        result = self._run_apply()
        self._chat_table_is_empty()
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertIn("COM2_DEPLOY_QUEUE_PRESENCE=PASS reason=beat_after_restart", out)
        self.assertIn("queue_presence:PASS", _summary(out))
        self._assert_no_device_id(result)

    def test_no_beat_within_the_wait_stops_without_a_rollback(self) -> None:
        self._queue_beat(-30)
        self._assert_stopped_without_rollback(self._run_apply(), "no_beat_after_restart")

    def test_no_pc_before_the_deploy_is_unverifiable_and_passes(self) -> None:
        self._queue_beat(-3600)
        result = self._run_apply()
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertIn("COM2_DEPLOY_QUEUE_PRESENCE=UNVERIFIABLE reason=no_beat_before_deploy", out)
        self.assertIn("queue_presence:UNVERIFIABLE", _summary(out))

    def test_an_unreadable_queue_database_is_not_read_as_no_pc(self) -> None:
        (self.queue / "queue.env").write_text(
            f"MESH_QUEUE_DB_PATH={self.tmp / 'absent' / 'queue.sqlite3'}\nPYTHONPATH={self.queue}\n",
            encoding="utf-8")
        self._assert_stopped_without_rollback(self._run_apply(), "queue_db_unreadable")


# --- D: the p01 snapshot ---------------------------------------------------------

class P01OwnSnapshotTest(_HARNESS.DeployHarness):
    scenario = "p01"

    def _older_snapshot(self) -> Path:
        old = self.p01 / "rollback" / "p01.older-run"
        old.mkdir()
        (old / "SNAPSHOT_ID").write_text("older-run\n", encoding="utf-8")
        # Newer mtime than anything this run creates: "newest on disk" picks it.
        future = dt.datetime.now().timestamp() + 3600
        os.utime(old, (future, future))
        return old

    def test_the_rollback_uses_this_runs_snapshot_not_the_newest_on_disk(self) -> None:
        self._older_snapshot()
        self._install_fails("p01")
        result = self._run_apply()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("p01:ROLLBACK ", _summary(result.stdout))
        marker = (self.p01 / "app" / "SNAPSHOT_ID").read_text(encoding="utf-8").strip()
        self.assertNotEqual(marker, "older-run")
        self.assertTrue(marker.startswith("p01.fake"), marker)

    def test_no_snapshot_from_this_run_is_a_failed_rollback(self) -> None:
        self._older_snapshot()
        before = (self.p01 / "app").resolve()
        (self.fakes / "no_snapshot_p01").write_text("1\n", encoding="utf-8")
        self._install_fails("p01")
        result = self._run_apply()
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertIn("p01:ROLLBACK_FAILED", _summary(out))
        self.assertIn("COM2_DEPLOY_P01_ROLLBACK=NO_SNAPSHOT_FROM_THIS_RUN", out)
        # The older run's snapshot was never put live.
        self.assertEqual((self.p01 / "app").resolve(), before)


if __name__ == "__main__":
    unittest.main()
