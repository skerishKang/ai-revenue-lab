"""A Chat migration that stops in the middle leaves the database as it was (offline).

Every case runs the real deploy_from_main.sh against the throwaway repository of the
deploy harness. The pending file adds a column and then an index that the rows already
in the table refuse. The column used to stay behind without a ledger row, so the same
file, its corrected version and every unrelated later deploy stopped on
"duplicate column name".
"""
from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from deploy_harness import BASH_BIN, BASH_BIN_SKIP_REASON, DeployHarness  # noqa: E402

PENDING = "002_new_owner.sql"
BROKEN = "ALTER TABLE t ADD COLUMN note TEXT;\nCREATE UNIQUE INDEX t_k ON t(k);\n"
CORRECTED = "ALTER TABLE t ADD COLUMN note TEXT;\nCREATE INDEX t_k ON t(k);\n"
OWN_TRANSACTION = "BEGIN IMMEDIATE;\nALTER TABLE t ADD COLUMN note TEXT;\nCOMMIT;\n"


@unittest.skipIf(BASH_BIN is None, BASH_BIN_SKIP_REASON)
class MigrationIsAllOrNothing(DeployHarness):
    scenario = "migration"

    def setUp(self) -> None:
        super().setUp()
        with sqlite3.connect(self.db) as con:
            con.execute("CREATE TABLE t (id INTEGER, k TEXT)")
            con.executemany("INSERT INTO t VALUES (?, ?)", [(1, "x"), (2, "x")])

    def _release(self, sql: str) -> None:
        """Publish a commit whose pending migration is ``sql`` and make it the target."""
        keep = self._head()
        self._git(str(self.ops), "checkout", "-q", "--detach", "origin/main")
        self._write("apps/padiem-chat/migrations/" + PENDING, sql)
        self.second = self._commit("migration text")
        self._git(str(self.ops), "push", "-q", "origin", "HEAD:main")
        self._git(str(self.ops), "fetch", "-q", "origin")
        self._git(str(self.ops), "checkout", "-q", "--detach", keep)

    def _state(self) -> tuple[list[str], bool]:
        with sqlite3.connect(self.db) as con:
            columns = [row[1] for row in con.execute("PRAGMA table_info(t)")]
            applied = con.execute(
                "SELECT COUNT(*) FROM padiem_local_migration_ledger WHERE name=?",
                (PENDING,)).fetchone()[0]
        return columns, applied == 1

    def test_a_failed_file_leaves_nothing_and_its_corrected_version_deploys(self) -> None:
        self._release(BROKEN)
        failed = self._run_apply()
        self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
        self.assertIn("CHAT_MIGRATION_APPLY_FAILED", failed.stdout + failed.stderr)
        self.assertEqual(self._state(), (["id", "k"], False))

        # The pre-deploy copy is named by the second and an existing name stops the run.
        # An operator's next deploy is minutes later; here it can be the same second.
        for copy in self.db.parent.glob(self.db.name + ".pre-deploy-*"):
            copy.rename(copy.with_name("first-run-" + copy.name))
        self._release(CORRECTED)
        deployed = self._run_apply()
        self.assertEqual(deployed.returncode, 0, deployed.stdout + deployed.stderr)
        self.assertEqual(self._state(), (["id", "k", "note"], True))

    def test_a_file_that_opens_its_own_transaction_still_applies(self) -> None:
        self._release(OWN_TRANSACTION)
        deployed = self._run_apply()
        self.assertEqual(deployed.returncode, 0, deployed.stdout + deployed.stderr)
        self.assertEqual(self._state(), (["id", "k", "note"], True))


if __name__ == "__main__":
    unittest.main()
