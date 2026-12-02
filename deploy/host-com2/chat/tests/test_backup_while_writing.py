"""The Chat backup takes one moment of a database another process keeps writing (#9315).

The daily backup failed with ``unverifiable_snapshot`` whenever the service
wrote a message during the copy: the old check counted the live database
after the copy had ended. These tests run a writer in
another process the whole time, the way the service does, and hold that the
copy passes, is one moment of the database, never kept the writer waiting,
and that a run that fails leaves nothing that looks like a backup.
"""
import fnmatch
import importlib.util
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]

# Rotation here and the offsite upload both pick backups by this pattern.
BACKUP_PATTERN = "chat-*.sqlite3"

WRITER = r'''
import sqlite3, sys, time
from pathlib import Path
db, progress, stop = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
connection = sqlite3.connect(db, isolation_level=None)
connection.execute("PRAGMA busy_timeout = 5000")
connection.execute("PRAGMA synchronous = NORMAL")
done, slowest = 0, 0.0
while not stop.exists():
    asked = time.perf_counter()
    connection.execute("BEGIN IMMEDIATE")
    seq = connection.execute("SELECT last_seq FROM conversations WHERE id = 'c1'").fetchone()[0] + 1
    connection.execute("INSERT INTO messages (conversation_id, seq, body) VALUES ('c1', ?, ?)",
                       (seq, "y" * 200))
    connection.execute("UPDATE conversations SET last_seq = ? WHERE id = 'c1'", (seq,))
    connection.execute("COMMIT")
    slowest = max(slowest, time.perf_counter() - asked)
    done += 1
    progress.write_text("%d %d %.6f" % (done, time.time_ns(), slowest))
    time.sleep(0.002)
connection.close()
'''


def load():
    spec = importlib.util.spec_from_file_location("chat_backup", HERE / "backup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_database(path: Path, messages: int) -> None:
    connection = sqlite3.connect(path, isolation_level=None)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
    connection.execute("CREATE TABLE projects (id TEXT PRIMARY KEY)")
    connection.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, last_seq INTEGER NOT NULL)")
    connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id TEXT, "
                       "seq INTEGER NOT NULL, body TEXT)")
    connection.execute("CREATE INDEX messages_by_conversation ON messages (conversation_id, seq)")
    connection.execute("INSERT INTO users VALUES ('u1')")
    connection.execute("INSERT INTO conversations VALUES ('c1', 0), ('c0', 0)")
    connection.execute("BEGIN")
    connection.executemany("INSERT INTO messages (conversation_id, seq, body) VALUES ('c0', ?, ?)",
                           ((number, "x" * 400) for number in range(messages)))
    connection.execute("COMMIT")
    connection.close()


def run(module, *args):
    """main() as the unit runs it: (exit code, what it printed or failed with)."""
    with unittest.mock.patch("sys.stdout") as output:
        try:
            code = module.main(list(args))
        except SystemExit as stop:
            return 1, str(stop.code)
    return code, "".join(str(call.args[0]) for call in output.write.call_args_list if call.args)


def leftovers(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir() if path.name.startswith(".chat-"))


class BackupWhileWriting(unittest.TestCase):
    def setUp(self):
        self.module = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "chat.sqlite3"
        self.dest = self.root / "backups"

    def tearDown(self):
        self.tmp.cleanup()

    def _progress(self, path: Path) -> tuple[int, int, float]:
        for _ in range(100):
            try:
                done, at, slowest = path.read_text().split()
                return int(done), int(at), float(slowest)
            except (OSError, ValueError):
                time.sleep(0.01)
        raise AssertionError("the writer reported no progress")

    def test_a_copy_taken_while_another_process_keeps_writing_passes_and_is_one_moment(self):
        make_database(self.db, messages=60_000)
        progress, stop = self.root / "progress", self.root / "stop"
        writer = subprocess.Popen([sys.executable, "-c", WRITER, str(self.db), str(progress), str(stop)])
        try:
            deadline = time.monotonic() + 30
            while not progress.exists() or self._progress(progress)[0] < 20:
                self.assertLess(time.monotonic(), deadline, "the writer did not start")
                time.sleep(0.01)
            started = time.time_ns()
            code, printed = run(self.module, "--db", str(self.db), "--dest", str(self.dest))
            ended = time.time_ns()
            time.sleep(0.2)
            done_after, last_at, slowest = self._progress(progress)
        finally:
            stop.write_text("stop")
            writer.wait(timeout=30)

        self.assertEqual(code, 0, printed)
        self.assertIn("CHAT_COM2_BACKUP=PASS", printed)
        # The writer went on committing while the copy was taken and was never held.
        self.assertGreater(last_at, ended)
        self.assertLess(slowest, 1.0)

        [copy] = self.dest.glob(BACKUP_PATTERN)
        connection = sqlite3.connect(f"file:{copy.as_posix()}?mode=ro", uri=True)
        try:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            last_seq = connection.execute("SELECT last_seq FROM conversations WHERE id='c1'").fetchone()[0]
            written, highest = connection.execute(
                "SELECT COUNT(*), MAX(seq) FROM messages WHERE conversation_id='c1'").fetchone()
            counts = {table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                      for table in self.module.TABLES}
        finally:
            connection.close()
        # One moment: every message the copy holds is the one its conversation row points at.
        self.assertGreater(written, 0)
        self.assertEqual((written, highest), (last_seq, last_seq))
        self.assertIn(" ".join(f"{name}={count}" for name, count in counts.items()), printed)
        live = sqlite3.connect(self.db)
        try:
            self.assertGreater(live.execute("SELECT last_seq FROM conversations WHERE id='c1'").fetchone()[0],
                               last_seq)
        finally:
            live.close()
        self.assertEqual(leftovers(self.dest), [])
        self.assertLess(started, ended)

    def test_a_copy_that_does_not_verify_leaves_nothing_that_looks_like_a_backup(self):
        make_database(self.db, messages=100)
        self.dest.mkdir()
        older = self.dest / "chat-20200101T000000Z.sqlite3"
        older.write_bytes(b"an older verified backup")
        with unittest.mock.patch.object(self.module, "check_copy", return_value="counts"):
            code, printed = run(self.module, "--db", str(self.db), "--dest", str(self.dest))
        self.assertEqual(code, 1)
        self.assertEqual(printed, "CHAT_COM2_BACKUP=FAIL reason=unverifiable_snapshot")
        self.assertEqual([path.name for path in self.dest.glob(BACKUP_PATTERN)], [older.name])
        self.assertEqual(older.read_bytes(), b"an older verified backup")
        self.assertEqual(leftovers(self.dest), [])

    def test_a_copy_that_breaks_partway_leaves_nothing_that_looks_like_a_backup(self):
        make_database(self.db, messages=100)

        def breaks(db_path, partial):
            partial.write_bytes(b"half a database")
            partial.with_name(partial.name + "-journal").write_bytes(b"journal")
            raise sqlite3.OperationalError("disk I/O error")

        with unittest.mock.patch.object(self.module, "take_copy", side_effect=breaks):
            code, printed = run(self.module, "--db", str(self.db), "--dest", str(self.dest))
        self.assertEqual(code, 1)
        self.assertEqual(printed, "CHAT_COM2_BACKUP=FAIL reason=copy_failed")
        self.assertEqual(list(self.dest.glob(BACKUP_PATTERN)), [])
        self.assertEqual(leftovers(self.dest), [])

    def test_what_a_killed_run_left_is_never_taken_for_a_backup_and_is_cleared(self):
        make_database(self.db, messages=100)
        self.dest.mkdir()
        killed = self.dest / ".chat-20200101T000000Z.sqlite3.partial"
        killed.write_bytes(b"half a database")
        (self.dest / (killed.name + "-journal")).write_bytes(b"journal")
        self.assertFalse(fnmatch.fnmatch(killed.name, BACKUP_PATTERN))

        code, printed = run(self.module, "--db", str(self.db), "--dest", str(self.dest), "--keep", "1")
        self.assertEqual(code, 0, printed)
        self.assertEqual(leftovers(self.dest), [])
        self.assertEqual(len(list(self.dest.glob(BACKUP_PATTERN))), 1)


if __name__ == "__main__":
    unittest.main()
