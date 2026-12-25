"""The `mesh` target: the MeshCentral identity goes out encrypted and comes back whole.

Everything here is made up: no real key, no network, no server. `FileSystemR2` stands
in for the bucket, and a plain folder for the server's data folder.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "offsite.py"
SPEC = importlib.util.spec_from_file_location("offsite_backup_mesh", TOOL)
offsite = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(offsite)
import offsite_mesh  # noqa: E402  (offsite.py puts its own folder on sys.path)

MONDAY = datetime(2026, 11, 2, 5, 10, tzinfo=timezone.utc)
DAILY = "offsite/v1/mesh/daily/20261102"
#: Strings that may appear in the data folder and nowhere else.
KEY_MARK = "fake-agentserver-key-body"
DB_MARK = "fake-device-name"


def _pem(label: str, body: str) -> bytes:
    return f"-----BEGIN {label}-----\n{body}\n-----END {label}-----\n".encode()


def _line(document: dict) -> bytes:
    return json.dumps(document).encode() + b"\n"


DB = b"".join(map(_line, (
    {"$$indexCreated": {"fieldName": "type", "unique": False, "sparse": False}},
    {"_id": "DatabaseIdentifier", "value": "fake"},
    {"_id": "node//one", "type": "node", "name": DB_MARK},
    {"_id": "node//gone", "type": "node"},
    {"_id": "node//gone", "$$deleted": True},
)))
WANTED = {
    "config.json": b'{"settings": {"agentPing": 60}}',
    "agentserver-cert-private.key": _pem("RSA PRIVATE KEY", KEY_MARK),
    "agentserver-cert-public.crt": _pem("CERTIFICATE", "agent"),
    "root-cert-private.key": _pem("RSA PRIVATE KEY", "root-key"),
    "root-cert-public.crt": _pem("CERTIFICATE", "root"),
    "webserver-cert-private.key": _pem("RSA PRIVATE KEY", "web-key"),
    "webserver-cert-public.crt": _pem("CERTIFICATE", "web"),
    "meshcentral.db": DB,
}
LEFT_OUT = ("meshcentral-events.db", "meshcentral-stats.db", "meshcentral-power.db",
            "meshcentral.db~", "mesherrors.txt", "config.json.old")


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.r2 = self.root / "r2"
        self.state = self.root / "state"
        self.data = self.root / "meshcentral-data"
        self.data.mkdir()
        for name, body in WANTED.items():
            (self.data / name).write_bytes(body)
        for name in LEFT_OUT:
            (self.data / name).write_bytes(b"must-not-travel\n")
        (self.data / "signedagents").mkdir()
        self.dumps = self.root / "lovetree"
        self.dumps.mkdir()
        (self.dumps / "lovetree-20261102.dump").write_bytes(b"PGDMP-fake")
        key = self.root / "offsite.key"
        key.write_text("ab" * 32, encoding="utf-8")
        self.env = {
            "OFFSITE_MESH_BACKUP": "on",
            "OFFSITE_R2_DIR": str(self.r2),
            "OFFSITE_STATE_DIR": str(self.state),
            "COM2_OFFSITE_KEY_FILE": str(key),
            "COM2_OFFSITE_KEY_ID": "com2-2026-11",
            "OFFSITE_LOVETREE_BACKUP_DIR": str(self.dumps),
            "OFFSITE_QUEUE_BACKUP_DIR": str(self.root / "no-queue"),
            "OFFSITE_CHAT_BACKUP_DIR": str(self.root / "no-chat"),
            "OFFSITE_BROKER_BACKUP_DIR": str(self.root / "no-broker"),
            "OFFSITE_D1_MOUNT_ROOT": str(self.root / "no-drive"),
        }
        source = offsite.SERVICES["mesh"]._replace(default_dir=str(self.data))
        for patcher in (
            mock.patch.dict(offsite.SERVICES, {"mesh": source}),
            mock.patch.object(offsite_mesh.time, "sleep"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, services=None):
        return offsite.run_upload(self.env, services=services, now=MONDAY, unit_dirs=())

    def _mesh(self) -> dict:
        return self._run(["mesh"])[0]

    def _restore(self, **overrides):
        options = {"service": "mesh", "backup_id": "20261102", "weekly_week": None,
                   "target": None, "replace": False, **overrides}
        return offsite.restore_generation(self.env, **options)

    def _cli(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env), mock.patch.object(offsite, "_now", lambda: MONDAY), \
                contextlib.redirect_stdout(out):
            code = offsite.main(list(argv))
        return code, out.getvalue()

    def _assert_fails(self, reason: str):
        row = self._mesh()
        self.assertEqual((row["status"], row["reason"]), (offsite.STATUS_FAIL, reason))
        self.assertEqual(offsite.run_outcome([row])["status"], "FAIL")
        self.assertFalse((self.r2 / f"{DAILY}.cbe1").exists())


class Switch(_Fixture):
    def test_anything_but_on_leaves_the_run_as_it_was(self):
        for value in (None, "", "off", "1", "true"):
            with self.subTest(value=value):
                self.env.pop("OFFSITE_MESH_BACKUP", None)
                if value is not None:
                    self.env["OFFSITE_MESH_BACKUP"] = value
                with mock.patch.object(offsite, "bundle", side_effect=AssertionError("read")):
                    rows = self._run()
                self.assertEqual([row["service"] for row in rows], [
                    "queue", "chat", "broker", "lovetree-db", "d1-chat", "d1-engine"])
                self.assertEqual(offsite.run_outcome(rows)["status"], "PASS")
                self.assertFalse((self.r2 / "offsite/v1/mesh").exists())

    def test_asking_for_mesh_by_name_while_it_is_off_is_refused(self):
        self.env["OFFSITE_MESH_BACKUP"] = "off"
        with self.assertRaises(offsite.OffsiteError) as caught:
            self._mesh()
        self.assertEqual(str(caught.exception), "mesh_backup_off")


class RoundTrip(_Fixture):
    def test_what_was_uploaded_unpacks_to_the_original_files_and_only_those(self):
        self.assertEqual(self._mesh()["status"], offsite.STATUS_OK)
        target = self.root / "restored"
        result = self._restore(target=target)
        self.assertEqual({p.name: p.read_bytes() for p in target.iterdir()}, WANTED)
        self.assertEqual(result["files"], len(WANTED))
        if os.name == "posix":
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)
            self.assertEqual({p.stat().st_mode & 0o777 for p in target.iterdir()}, {0o600})

    def test_no_plaintext_is_left_on_disk_or_in_the_output(self):
        code, uploaded = self._cli("upload", "--service", "mesh")
        self.assertEqual(code, 0, uploaded)
        code, checked = self._cli("restore", "--service", "mesh", "--date", "20261102")
        self.assertEqual(code, 0, checked)
        code, rehearsed = self._cli("rehearse", "--service", "mesh")
        self.assertEqual(code, 0, rehearsed)
        everywhere = {"output": (uploaded + checked + rehearsed).encode()}
        for path in self.root.rglob("*"):
            if path.is_file() and self.data not in path.parents:
                everywhere[str(path)] = path.read_bytes()
        self.assertIn(str(self.r2 / f"{DAILY}.cbe1"), everywhere)
        for where, body in everywhere.items():
            for mark in (KEY_MARK, DB_MARK, "agentserver-cert"):
                self.assertNotIn(mark.encode(), body, where)

    def test_restore_never_writes_into_a_folder_that_has_files(self):
        self._mesh()
        for options, reason in (
            ({"target": self.data}, "restore_target_not_empty"),
            ({"target": self.data, "replace": True}, "mesh_restore_never_replaces"),
        ):
            with self.assertRaises(offsite.OffsiteError) as caught:
                self._restore(**options)
            self.assertEqual(str(caught.exception), reason)
        self.assertEqual((self.data / "config.json").read_bytes(), WANTED["config.json"])

    def test_a_changed_stored_copy_is_refused(self):
        self._mesh()
        payload = self.r2 / f"{DAILY}.cbe1"
        body = bytearray(payload.read_bytes())
        body[-1] ^= 0xFF
        payload.write_bytes(bytes(body))
        with self.assertRaises(offsite.OffsiteError) as caught:
            self._restore(target=self.root / "restored")
        self.assertEqual(str(caught.exception), "restore_hash_mismatch")
        self.assertFalse((self.root / "restored").exists())


class OtherTargets(_Fixture):
    def test_a_mesh_failure_is_one_row_and_the_others_are_still_uploaded(self):
        (self.data / "agentserver-cert-private.key").unlink()
        rows = {row["service"]: row for row in self._run()}
        self.assertEqual(rows["lovetree-db"]["status"], offsite.STATUS_OK)
        self.assertEqual(rows["mesh"]["reason"], "mesh_file_missing:agentserver-cert-private.key")
        self.assertEqual(offsite.run_outcome(list(rows.values())), {
            "status": "FAIL", "failed": ["mesh"], "uploaded": 1})

    def test_mesh_runs_last_and_its_store_or_unknown_error_stays_its_own(self):
        real = offsite.FileSystemR2(self.r2)
        put = real.put
        for error, reason in ((offsite.OffsiteError("r2_unreachable"), "r2_unreachable"),
                              (RuntimeError(KEY_MARK), "mesh_RuntimeError")):
            real.operations.clear()

            def refuse(key, data, error=error):
                if "/mesh/" in key:
                    raise error
                put(key, data)

            with mock.patch.object(real, "put", refuse), \
                    mock.patch.object(offsite, "_store_from_env", lambda env: real):
                rows = self._run(["mesh", "lovetree-db"])
            self.assertEqual([row["service"] for row in rows], ["mesh", "lovetree-db"])
            self.assertEqual((rows[0]["status"], rows[0]["reason"]), (offsite.STATUS_FAIL, reason))
            self.assertEqual(rows[1]["status"], offsite.STATUS_OK)
            self.assertTrue(any("/lovetree-db/" in key for _, key in real.operations))


class NotASuccess(_Fixture):
    def test_missing_files(self):
        for name in ("config.json", "meshcentral.db", *offsite_mesh.REQUIRED_PEM):
            with self.subTest(name=name):
                (self.data / name).unlink()
                self._assert_fails(f"mesh_file_missing:{name}")
                (self.data / name).write_bytes(WANTED[name])

    def test_empty_files(self):
        for name in WANTED:
            with self.subTest(name=name):
                (self.data / name).write_bytes(b"")
                self._assert_fails(f"mesh_file_empty:{name}")
                (self.data / name).write_bytes(WANTED[name])

    def test_a_missing_data_folder(self):
        source = offsite.SERVICES["mesh"]._replace(default_dir=str(self.root / "nowhere"))
        with mock.patch.dict(offsite.SERVICES, {"mesh": source}):
            self._assert_fails("mesh_data_unreadable")

    def test_a_database_that_cannot_be_read_back(self):
        for body, reason in (
            (DB[:-20], "mesh_db_torn"),                          # stopped inside a line
            (DB + b"not json\n", "mesh_db_unreadable"),
            (DB + b"\x00" * 16 + b"\n", "mesh_db_unreadable"),
            (_line({"_id": "node//one"}), "mesh_db_unreadable"),  # not a server's main DB
            (DB + _line({"_id": "DatabaseIdentifier", "$$deleted": True}), "mesh_db_unreadable"),
        ):
            with self.subTest(reason=reason, size=len(body)):
                (self.data / "meshcentral.db").write_bytes(body)
                self._assert_fails(reason)

    def test_a_key_or_config_with_the_wrong_shape(self):
        for name, body, reason in (
            ("root-cert-private.key", b"garbage", "mesh_file_not_pem:root-cert-private.key"),
            ("config.json", b"{broken", "mesh_config_unreadable"),
        ):
            with self.subTest(name=name):
                (self.data / name).write_bytes(body)
                self._assert_fails(reason)
                (self.data / name).write_bytes(WANTED[name])

    @unittest.skipIf(os.name != "posix", "links need a posix host")
    def test_a_link_is_refused(self):
        (self.data / "extra.key").symlink_to(self.root / "offsite.key")
        self._assert_fails("mesh_file_unreadable:extra.key")


class RunningServer(_Fixture):
    def test_a_half_written_line_is_read_again(self):
        copies = iter((DB + b'{"_id": "node//t', DB + _line({"_id": "node//two"})))
        read = offsite_mesh._read_regular
        with mock.patch.object(
            offsite_mesh, "_read_regular",
            lambda path: next(copies) if path.name == "meshcentral.db" else read(path),
        ):
            files = offsite_mesh.capture(self.data)
        self.assertEqual(files["meshcentral.db"], DB + _line({"_id": "node//two"}))

    def test_copies_taken_while_the_file_grows_and_is_compacted_are_whole(self):
        path = self.data / "meshcentral.db"
        stop, written = threading.Event(), []

        def serve():
            count = 0
            while not stop.is_set():
                count += 1
                with path.open("ab") as handle:
                    handle.write(_line({"_id": "counter", "value": count, "pad": "x" * 4000}))
                if count % 20 == 0:
                    fresh = path.with_name("meshcentral.db~")
                    fresh.write_bytes(DB + _line({"_id": "counter", "value": count}))
                    # Windows refuses to rename over a file someone is reading; Linux does not.
                    with contextlib.suppress(PermissionError):
                        os.replace(fresh, path)
                written.append(count)

        server = threading.Thread(target=serve)
        server.start()
        try:
            seen = []
            for _ in range(40):
                lines = offsite_mesh._read_database(path).splitlines()
                offsite_mesh.check_database(b"\n".join(lines) + b"\n")
                seen.append(json.loads(lines[-1]).get("value", 0))
        finally:
            stop.set()
            server.join()
        counts = [value for value in seen if isinstance(value, int)]
        self.assertEqual(counts, sorted(counts))  # each copy is one later moment
        self.assertGreater(len(written), 0)


if __name__ == "__main__":
    unittest.main()
