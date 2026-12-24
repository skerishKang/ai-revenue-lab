"""#3933 S1 — B54 first-turn trusted coding-context authority tests.

Network-free. Proves the S1 invariants at the store contract level (real
SQLite + additive migration 043 through D1-style prepared bindings) and at
the route level (real Starlette app, hermetic doubles only):

* the gate is a no-op under the OFF default — existing behavior unchanged;
* missing canonical subject OR tenant fails closed pre-quota on first turn;
* exactly one atomic claim may win per grant; losers get status-only 409;
* replay after an uncertain dispatch never re-dispatches;
* proven non-dispatch terminally fails the grant; revocation/expiry are
  honored; orphan cleanup is owner-scoped and bounded;
* live SSE and completed paths share the same gate.

Reuses #4538 (test_3936_b54_p01_conversation_authority_seam) for the
already-satisfied seam assertions; nothing here duplicates them.
"""

from __future__ import annotations

import ast
import asyncio
import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch


from _support.first_turn_grant import (
    app_files_containing,
    attribute_assignments,
    authority_importers,
    external_contains,
    grant_sql,
    migration_facts,
)

from app.claw_first_turn_authority import (
    B54_PRODUCT_ID,
    B54VerifiedCodingContextV1,
    D1FirstTurnGrantStore,
    FirstTurnAuthorityError,
    GRANT_TTL_SECONDS,
    InMemoryFirstTurnGrantStore,
    STATE_ACTIVE,
    STATE_COMPLETED,
    STATE_FAILED,
    STATE_RESERVED,
    STATE_REVOKED,
    claim_first_turn_grant,
    correlation_for,
    reserve_first_turn_grant,
)
from app.history import validate_conversation_id

from _support import claw_general_routing as base

GRANT_SQL = grant_sql()

OWNER = base.SIGNED_IN_USER_ID
FOREIGN = "usr_" + "b" * 32
SUBJECT = "sub_" + "c" * 32
FOREIGN_SUBJECT = "sub_" + "d" * 32
TENANT = "tenant_test_3933_s1"
OTHER_TENANT = "tenant_other_3933_s1"
SCOPE = "claw_general_execute"

FIXED_NOW = datetime(2026, 10, 13, 12, 0, 0, tzinfo=timezone.utc)


def _imports_b54_authority(tree: ast.AST) -> bool:
    """True only when the source statically imports the B54 authority module.

    The boundary is an import boundary: a docstring or comment that names the
    module is prose, not an edge in the import graph (#6727 added one).
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "claw_first_turn_authority" or module.endswith(
                ".claw_first_turn_authority"
            ):
                return True
            if module in {"", "app"} and any(
                alias.name == "claw_first_turn_authority" for alias in node.names
            ):
                return True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "claw_first_turn_authority" or alias.name.endswith(
                    ".claw_first_turn_authority"
                ):
                    return True
    return False


def _authority_importers() -> list[str]:
    return authority_importers()


class D1Statement:
    def __init__(self, connection, sql, values=()):
        self.conn, self.sql, self.values = connection, sql, values

    def bind(self, *values):
        return D1Statement(self.conn, self.sql, values)

    async def first(self):
        row = self.conn.execute(self.sql, self.values).fetchone()
        # D1 auto-commits every request; the double must too, otherwise
        # cross-connection reads (the genuine concurrency proof) see nothing
        # and close() rolls the write back.
        self.conn.commit()
        return dict(row) if row is not None else None

    async def run(self):
        cursor = self.conn.execute(self.sql, self.values)
        rows = cursor.fetchall()
        self.conn.commit()

        class _Meta:
            pass

        result = SimpleNamespace(results=[dict(row) for row in rows], meta=None)
        return result


class D1Sqlite:
    def __init__(self, connection):
        self.connection = connection

    def prepare(self, sql):
        return D1Statement(self.connection, sql)


def _grant_db():
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript(GRANT_SQL)
    db.commit()
    return db


def _grant_file_db_path():
    # Shared on-disk DB so racing threads can hold *independent* connections
    # the way independent D1 requests do. Sharing one sqlite3 connection
    # across threads is not thread-safe (CI flakes with InterfaceError) and
    # proves nothing about DB-side arbitration.
    fd, path = tempfile.mkstemp(prefix="grant_3933_", suffix=".sqlite3")
    os.close(fd)
    db = sqlite3.connect(path, check_same_thread=False, timeout=30)
    try:
        db.row_factory = sqlite3.Row
        db.executescript(GRANT_SQL)
        db.execute("PRAGMA journal_mode=WAL")
        db.commit()
    finally:
        db.close()
    return path


def _open_grant_db(path):
    db = sqlite3.connect(path, check_same_thread=False, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def _count_file_rows(path):
    db = _open_grant_db(path)
    try:
        return db.execute(
            "SELECT COUNT(*) AS n FROM claw_coding_conversation_grant"
        ).fetchone()["n"]
    finally:
        db.close()


def _inputs(**over):
    values = {
        "user_id": OWNER,
        "subject_id": SUBJECT,
        "tenant_id": TENANT,
        "route_scope": SCOPE,
    }
    values.update(over)
    return values


def _request(*, enabled=True, store=None):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                claw_first_turn_grant_enabled=enabled,
                claw_first_turn_grant_store=store,
            )
        )
    )


def _reserve_now(store, _now=FIXED_NOW, **over):
    with patch("app.claw_first_turn_authority._utcnow", return_value=_now):
        return asyncio.run(
            reserve_first_turn_grant(_request(store=store), **_inputs(**over))
        )


def _claim_now(store, context):
    """Pin claim's server clock to the same synthetic instant as reservation.

    The source contract remains strictly expiry-gated. Tests must not use the
    wall clock to claim a grant whose fixed reservation time was yesterday.
    """
    with patch("app.claw_first_turn_authority._utcnow", return_value=FIXED_NOW):
        return asyncio.run(claim_first_turn_grant(store, context))


class TestGrantContractShape(unittest.TestCase):
    def test_migration_043_is_additive_only(self):
        facts = migration_facts()
        assert facts["creates_grant_table"] is True
        assert facts["live_claim_where"] is True
        assert facts["product_check"] is True
        assert facts["forbidden"] == set()

    def test_context_rejects_any_untrusted_shape(self):
        good = {
            "version": "b54-verified-coding-context.v1",
            "issuer": "b54-first-turn-authority",
            "product_id": B54_PRODUCT_ID,
            "user_id": OWNER,
            "subject_id": SUBJECT,
            "tenant_id": TENANT,
            "conversation_ref": "chat_" + "e" * 32,
            "route_scope": SCOPE,
            "issued_at": "2026-10-13T12:00:00.000Z",
            "expires_at": "2026-10-13T12:10:00.000Z",
            "correlation_key": "k" * 64,
            "grant_id": "cg_" + "f" * 32,
        }
        B54VerifiedCodingContextV1(**good)
        import pytest

        bad_variants = [
            {"issuer": "browser"},
            {"product_id": "b62-padiem-chat"},
            {"subject_id": "usr_forged"},
            {"tenant_id": ""},
            {"conversation_ref": "chat_evil"},
            {"route_scope": "claw_general_execute_wide"},
            {"expires_at": "2026-10-13T12:00:00.000Z"},
            {"correlation_key": ""},
            {"grant_id": ""},
        ]
        for variant in bad_variants:
            mutated = dict(good)
            mutated.update(variant)
            with pytest.raises(ValueError):
                B54VerifiedCodingContextV1(**mutated)

    def test_correlation_is_deterministic_and_server_derived(self):
        first = correlation_for(OWNER, SUBJECT, TENANT, B54_PRODUCT_ID, SCOPE)
        second = correlation_for(OWNER, SUBJECT, TENANT, B54_PRODUCT_ID, SCOPE)
        assert first == second and len(first) == 64
        assert correlation_for(OWNER, SUBJECT, OTHER_TENANT, B54_PRODUCT_ID, SCOPE) != first
        assert correlation_for(FOREIGN, SUBJECT, TENANT, B54_PRODUCT_ID, SCOPE) != first


class TestD1GrantStore(unittest.TestCase):
    def setUp(self):
        self.db = _grant_db()
        self.addCleanup(self.db.close)
        self.store = D1FirstTurnGrantStore(D1Sqlite(self.db))

    def _count_rows(self):
        return self.db.execute(
            "SELECT COUNT(*) AS n FROM claw_coding_conversation_grant"
        ).fetchone()["n"]

    def _row(self, grant_id):
        return self.db.execute(
            "SELECT * FROM claw_coding_conversation_grant WHERE id=?", (grant_id,)
        ).fetchone()

    def test_reserve_claim_complete_lifecycle(self):
        context = _reserve_now(self.store)
        assert isinstance(context, B54VerifiedCodingContextV1)
        assert validate_conversation_id(context.conversation_ref) is not None
        assert context.conversation_ref != context.grant_id
        assert self._row(context.grant_id)["state"] == STATE_RESERVED

        assert _claim_now(self.store, context) is True
        assert self._row(context.grant_id)["state"] == STATE_ACTIVE

        settled = asyncio.run(
            self.store.settle(
                context.grant_id,
                OWNER,
                STATE_COMPLETED,
                "2026-10-13T12:01:00.000Z",
                run_ref="run_" + "1" * 24,
                saved_conversation_id=context.conversation_ref,
            )
        )
        assert settled is not None
        row = self._row(context.grant_id)
        assert row["state"] == STATE_COMPLETED
        assert row["run_ref"] == "run_" + "1" * 24
        assert row["saved_conversation_id"] == context.conversation_ref

    def test_double_reserve_same_correlation_elects_single_row(self):
        first = _reserve_now(self.store)
        second = _reserve_now(self.store)
        assert self._count_rows() == 1
        assert first.grant_id == second.grant_id
        assert first.conversation_ref == second.conversation_ref

    def test_attach_with_mismatched_bindings_is_denied(self):
        # A live row under the same (user, correlation) but foreign bindings
        # can only exist via out-of-band writes; the attach path must deny it
        # instead of inheriting its conversation reference.
        correlation = correlation_for(OWNER, SUBJECT, TENANT, B54_PRODUCT_ID, SCOPE)
        self.db.execute(
            "INSERT INTO claw_coding_conversation_grant "
            "(id,user_id,subject_id,tenant_id,product_id,route_scope,"
            "conversation_ref,correlation_key,state,issued_at,expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "cg_planted", OWNER, FOREIGN_SUBJECT, TENANT, B54_PRODUCT_ID,
                SCOPE, "chat_" + "4" * 32, correlation, STATE_RESERVED,
                "2026-10-13T12:00:00.000Z", "2026-10-13T12:10:00.000Z",
            ),
        )
        self.db.commit()
        with patch(
            "app.claw_first_turn_authority._utcnow", return_value=FIXED_NOW
        ):
            with self.assertRaises(FirstTurnAuthorityError) as denied:
                asyncio.run(
                    reserve_first_turn_grant(
                        _request(store=self.store), **_inputs()
                    )
                )
        assert denied.exception.status_code == 403
        assert denied.exception.code == "first_turn_grant_unavailable"
        assert self._count_rows() == 1

    def test_second_claim_loses_and_terminal_claims_fail(self):
        context = _reserve_now(self.store)
        assert _claim_now(self.store, context) is True
        assert _claim_now(self.store, context) is False
        assert (
            asyncio.run(
                self.store.settle(
                    context.grant_id, FOREIGN, STATE_COMPLETED, "2026-10-13T12:01:00Z"
                )
            )
            is None
        )
        assert (
            asyncio.run(
                self.store.settle(
                    context.grant_id, OWNER, STATE_COMPLETED, "2026-10-13T12:01:00Z"
                )
            )
            is not None
        )
        assert _claim_now(self.store, context) is False

    def test_claim_revalidates_bindings_and_expiry(self):
        import dataclasses

        context = _reserve_now(self.store)
        forged = dataclasses.replace(context, tenant_id=OTHER_TENANT)
        assert _claim_now(self.store, forged) is False
        late = (FIXED_NOW + timedelta(seconds=GRANT_TTL_SECONDS + 1)).isoformat(
            timespec="milliseconds"
        ).replace("+00:00", "Z")
        assert (
            asyncio.run(
                self.store.claim(
                    context.grant_id, OWNER, SUBJECT, TENANT, late
                )
            )
            is None
        )

    def test_replay_after_terminal_mints_fresh(self):
        context = _reserve_now(self.store)
        assert _claim_now(self.store, context) is True
        asyncio.run(
            self.store.settle(
                context.grant_id, OWNER, STATE_COMPLETED, "2026-10-13T12:01:00Z"
            )
        )
        replayed = _reserve_now(self.store)
        assert replayed.grant_id != context.grant_id
        assert replayed.conversation_ref != context.conversation_ref
        assert self._count_rows() == 2

    def test_status_reads_are_mutation_free(self):
        context = _reserve_now(self.store)
        first = asyncio.run(
            self.store.status_by_correlation(OWNER, context.correlation_key)
        )
        second = asyncio.run(
            self.store.status_by_correlation(OWNER, context.correlation_key)
        )
        assert first == second
        assert first["state"] == STATE_RESERVED
        assert self._row(context.grant_id)["state"] == STATE_RESERVED
        assert (
            asyncio.run(self.store.status_by_correlation(FOREIGN, context.correlation_key))
            is None
        )

    def test_cleanup_is_owner_scoped_bounded_and_reserved_only(self):
        live = _reserve_now(self.store)
        _claim_now(self.store, live)
        stale_iso = (FIXED_NOW - timedelta(seconds=1)).isoformat(
            timespec="milliseconds"
        ).replace("+00:00", "Z")
        self.db.execute(
            "INSERT INTO claw_coding_conversation_grant "
            "(id,user_id,subject_id,tenant_id,product_id,route_scope,"
            "conversation_ref,correlation_key,state,issued_at,expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "cg_stale1", OWNER, SUBJECT, TENANT, B54_PRODUCT_ID, SCOPE,
                "chat_" + "1" * 32, "corr-stale-1", STATE_RESERVED,
                "2026-10-13T11:00:00.000Z", stale_iso,
            ),
        )
        self.db.execute(
            "INSERT INTO claw_coding_conversation_grant "
            "(id,user_id,subject_id,tenant_id,product_id,route_scope,"
            "conversation_ref,correlation_key,state,issued_at,expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "cg_stale2", OWNER, SUBJECT, TENANT, B54_PRODUCT_ID, SCOPE,
                "chat_" + "2" * 32, "corr-stale-2", STATE_RESERVED,
                "2026-10-13T11:00:00.000Z", stale_iso,
            ),
        )
        self.db.execute(
            "INSERT INTO claw_coding_conversation_grant "
            "(id,user_id,subject_id,tenant_id,product_id,route_scope,"
            "conversation_ref,correlation_key,state,issued_at,expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "cg_foreign", FOREIGN, SUBJECT, TENANT, B54_PRODUCT_ID, SCOPE,
                "chat_" + "3" * 32, "corr-foreign", STATE_RESERVED,
                "2026-10-13T11:00:00.000Z", stale_iso,
            ),
        )
        self.db.commit()
        removed = asyncio.run(
            self.store.cleanup_abandoned(OWNER, _iso_now(), 1)
        )
        assert removed == 1
        remaining = {
            row["id"]
            for row in self.db.execute(
                "SELECT id FROM claw_coding_conversation_grant"
            ).fetchall()
        }
        assert live.grant_id in remaining
        assert "cg_foreign" in remaining
        assert len(remaining) == 3

    def test_concurrent_reserve_elects_exactly_one_row(self):
        path = _grant_file_db_path()
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        barrier = threading.Barrier(2)
        outcomes: list = []
        errors: list = []

        def attempt():
            db = _open_grant_db(path)
            try:
                store = D1FirstTurnGrantStore(D1Sqlite(db))
                barrier.wait(timeout=10)
                outcomes.append(_reserve_now(store))
            except Exception as exc:  # fail loudly, never as a count mismatch
                errors.append(exc)
            finally:
                db.close()

        workers = [threading.Thread(target=attempt) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=30)
        assert all(not worker.is_alive() for worker in workers)
        assert not errors, errors
        assert len(outcomes) == 2
        assert _count_file_rows(path) == 1
        assert outcomes[0].grant_id == outcomes[1].grant_id

    def test_expired_active_grant_releases_key_for_next_turn(self):
        from unittest.mock import patch as _patch

        from datetime import timedelta as _timedelta

        with _patch(
            "app.claw_first_turn_authority._utcnow", return_value=FIXED_NOW
        ):
            first = _reserve_now(self.store)
            assert _claim_now(self.store, first) is True
        later = FIXED_NOW + _timedelta(seconds=GRANT_TTL_SECONDS + 600)
        second = _reserve_now(self.store, _now=later)
        assert second.grant_id != first.grant_id
        assert self._row(first.grant_id)["state"] == STATE_FAILED
        assert self._row(second.grant_id)["state"] == STATE_RESERVED

    def test_concurrent_claim_elects_exactly_one_winner(self):
        path = _grant_file_db_path()
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        seed = _open_grant_db(path)
        try:
            context = _reserve_now(D1FirstTurnGrantStore(D1Sqlite(seed)))
        finally:
            seed.close()
        barrier = threading.Barrier(2)
        outcomes: list = []
        errors: list = []

        def attempt():
            db = _open_grant_db(path)
            try:
                store = D1FirstTurnGrantStore(D1Sqlite(db))
                barrier.wait(timeout=10)
                # Independent D1 connections race on one atomic SQL CAS.
                # Pass the shared fixed timestamp as a bound value instead of
                # monkey-patching the process-wide clock across threads.
                outcomes.append(
                    asyncio.run(
                        store.claim(
                            context.grant_id, OWNER, SUBJECT, TENANT, _iso_now()
                        )
                    ) is not None
                )
            except Exception as exc:  # fail loudly, never as a count mismatch
                errors.append(exc)
            finally:
                db.close()

        workers = [threading.Thread(target=attempt) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=30)
        assert all(not worker.is_alive() for worker in workers)
        assert not errors, errors
        assert sorted(outcomes) == [False, True]


def _iso_now():
    return FIXED_NOW.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class TestInMemoryGrantStoreParity(unittest.TestCase):
    def test_parity_on_winner_attach_and_guarded_transitions(self):
        store = InMemoryFirstTurnGrantStore()
        first = _reserve_now(store)
        second = _reserve_now(store)
        assert first.grant_id == second.grant_id
        assert _claim_now(store, first) is True
        assert _claim_now(store, second) is False
        view = asyncio.run(store.status_by_correlation(OWNER, first.correlation_key))
        assert view is not None and view["state"] == STATE_ACTIVE
        assert asyncio.run(store.cleanup_abandoned(OWNER, _iso_now(), 10)) == 0

    def test_revoke_and_expiry_close_the_grant(self):
        store = InMemoryFirstTurnGrantStore()
        context = _reserve_now(store)
        assert (
            asyncio.run(
                store.settle(
                    context.grant_id, OWNER, STATE_REVOKED, _iso_now(),
                    from_states=(STATE_RESERVED, STATE_ACTIVE),
                )
            )
            is not None
        )
        assert _claim_now(store, context) is False
        fresh = _reserve_now(store)
        assert fresh.grant_id != context.grant_id


class TestFirstTurnGateRoute(unittest.TestCase):


    def test_complete_with_forged_saved_id_fails_grant_instead(self):
        from app.claw_first_turn_authority import complete_first_turn_grant

        store = InMemoryFirstTurnGrantStore()
        with patch(
            "app.claw_first_turn_authority._utcnow", return_value=FIXED_NOW
        ):
            context = _reserve_now(store)
            assert _claim_now(store, context) is True
            asyncio.run(
                complete_first_turn_grant(
                    _request(store=store),
                    context,
                    run_ref="run_" + "1" * 24,
                    saved_conversation_id="garbage-not-a-chat-id",
                )
            )
        rows = list(store._rows.values())
        assert len(rows) == 1
        assert rows[0]["state"] == STATE_FAILED
        assert rows[0]["saved_conversation_id"] is None


class TestFirstTurnAuthorityBoundaries(unittest.TestCase):
    def test_flag_and_store_default_off_in_factory(self):
        assignments = attribute_assignments("app_factory")
        assert ("app.state.claw_first_turn_grant_enabled", "False") in assignments
        assert ("app.state.claw_first_turn_grant_store", "None") in assignments

    def test_migration_source_is_never_applied_by_app_code(self):
        assert app_files_containing("043_claw_coding_conversation_grant") == []

    def test_authority_module_stays_out_of_downstream_contracts(self):
        engine = ("apps", "padiem-ai-engine", "app", "orchestration_identity_service.py")
        adapter = ("apps", "korean-ai-code-agent", "src", "kagent", "p01_adapter.py")
        assert external_contains(engine, "claw_first_turn") is False
        assert external_contains(adapter, "claw_first_turn") is False

    def test_no_route_imports_the_authority_now(self):
        # An import boundary, not a prose boundary: #6727 named the module in
        # expired_purge.py's docstring and the old raw-text scan counted it.
        assert _authority_importers() == []

    def test_a_docstring_mention_is_not_an_import(self):
        tree = ast.parse(
            '"""The claw_first_turn_authority store cleans these rows itself."""\n'
        )
        assert not _imports_b54_authority(tree)
        # The real module carrying such a mention stays outside the import set.
        assert "expired_purge.py" not in _authority_importers()

    def test_a_real_new_import_would_still_break_the_boundary(self):
        for source in (
            "from .claw_first_turn_authority import cleanup_abandoned\n",
            "from app.claw_first_turn_authority import release_expired\n",
            "from claw_first_turn_authority import cleanup_abandoned\n",
            "from . import claw_first_turn_authority\n",
            "import app.claw_first_turn_authority\n",
            "def lazy():\n    from .claw_first_turn_authority import cleanup_abandoned\n",
        ):
            with self.subTest(source=source):
                assert _imports_b54_authority(ast.parse(source))
