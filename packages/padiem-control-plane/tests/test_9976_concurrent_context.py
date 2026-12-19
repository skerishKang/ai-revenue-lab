"""Two independent local SQLite clients contend at the real context transaction.

This emulates transactionSync, not Cloudflare's Durable Object scheduler.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
import types

from test_identity_connector_account_key_read_rpc import (
    _AlarmStorage, _worker_mod, authority, owner, read, CONTEXT, B62, USER_A,
)
from test_lovetree_identity_registration import _Sql
from canonical_connector_account_write_rpc import CONNECTOR_CONTEXT_ENSURE_SWITCH


def test_two_authorities_contend_and_ensure_one_context(tmp_path):
    source = authority()
    setattr(source.env, CONNECTOR_CONTEXT_ENSURE_SWITCH, "true")
    subject, _, _ = owner(source, context=False)
    path = tmp_path / "authority.sqlite"
    initial = sqlite3.connect(path)
    source._storage.connection.backup(initial)
    initial.close()
    source._storage.connection.close()

    held = threading.Event()
    attempting = threading.Event()
    release = threading.Event()
    busy = threading.Event()

    class FileStorage(_AlarmStorage):
        def __init__(self, role):
            self.connection = sqlite3.connect(path, isolation_level=None, timeout=5,
                                              check_same_thread=False)
            self.sql = _Sql(self.connection)
            self.role = role
            self.armed = False

        def transactionSync(self, operation):
            if not self.armed:
                return super().transactionSync(operation)
            if self.role == "holder":
                def gated():
                    held.set()  # BEGIN IMMEDIATE has completed; transaction is open.
                    if not release.wait(5):
                        raise TimeoutError("holder not released")
                    return operation()
                return super().transactionSync(gated)
            if not held.wait(5):
                raise TimeoutError("holder did not acquire transaction")
            # Prove another connection cannot acquire the write lock now.
            self.connection.execute("PRAGMA busy_timeout=0")
            try:
                self.connection.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY:
                    raise
                busy.set()
            else:
                self.connection.execute("ROLLBACK")
                raise AssertionError("expected SQLite write-lock contention")
            self.connection.execute("PRAGMA busy_timeout=5000")
            self.connection.set_trace_callback(
                lambda sql: attempting.set() if sql == "BEGIN IMMEDIATE" else None
            )
            try:
                return super().transactionSync(operation)
            finally:
                self.connection.set_trace_callback(None)

    stores = [FileStorage("holder"), FileStorage("contender")]
    try:
        objects = []
        for store in stores:
            obj = _worker_mod.CanonicalIdentityDurableObject(
                types.SimpleNamespace(storage=store), source.env
            )
            objects.append(obj)
        for store in stores:
            store.armed = True
        payload = {"product_id": B62, "product_user_id": USER_A}

        def invoke(obj):
            return asyncio.run(obj.ensure_connector_context_for_product_user(dict(payload)))

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(invoke, objects[0])
            try:
                assert held.wait(5), "first ensure never held its write transaction"
                second = pool.submit(invoke, objects[1])
                assert busy.wait(5), "contender did not observe SQLITE_BUSY"
                assert attempting.wait(5), "contender did not attempt its real transaction"
                assert not first.done() and not second.done()
            finally:
                release.set()
            assert first.result(timeout=10) == {"ok": True}
            assert second.result(timeout=10) == {"ok": True}

        rows = stores[0].connection.execute(
            "SELECT * FROM canonical_connector_context WHERE product_id=? AND subject_id=?",
            (B62, subject),
        ).fetchall()
        assert len(rows) == 1
        first_context = read(objects[0], CONTEXT, subject)
        second_context = read(objects[1], CONTEXT, subject)
        assert first_context["ok"] is True
        assert first_context == second_context
    finally:
        release.set()
        for store in stores:
            store.connection.close()
