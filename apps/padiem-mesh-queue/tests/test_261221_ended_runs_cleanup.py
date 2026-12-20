"""Old queue run-end markers are pruned on the existing queue cleanup pass."""
from __future__ import annotations

import asyncio
import datetime
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT.parents[1] / "apps" / "padiem-chat"
sys.path.insert(0, str(CHAT))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(CHAT / "tests"))

from app.d1_sqlite import SqliteD1  # noqa: E402
from background_history import QueueHistoryStore  # noqa: E402
from schema import apply  # noqa: E402


def _iso(hours_ago: int) -> str:
    moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 15))


def test_the_queue_cleanup_pass_drops_only_old_run_end_markers():
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    apply(connection)
    try:
        async def owns(run_id, user_id):
            return False

        store = QueueHistoryStore(SqliteD1(connection), run_ownership=owns)
        connection.executemany(
            "INSERT INTO queue_ended_runs(user_id, run_id, ended_at) VALUES (?,?,?)",
            [("user-old", "run-old", _iso(25)), ("user-fresh", "run-fresh", _iso(23))],
        )
        connection.commit()

        assert _run(store.oldest_pending_oracle_mesh_dispatch()) is None
        rows = connection.execute(
            "SELECT user_id, run_id FROM queue_ended_runs ORDER BY run_id").fetchall()
        assert [tuple(row) for row in rows] == [("user-fresh", "run-fresh")]
    finally:
        connection.close()
