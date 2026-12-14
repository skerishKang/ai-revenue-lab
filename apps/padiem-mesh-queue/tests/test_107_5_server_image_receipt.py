"""Server receipt contract for optional image classification."""
import asyncio
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from queue_result_attempt_support import (
    OWNER, _attempts, _claim, _post, _wire, result_stack,
)


@pytest.mark.parametrize("flag", [True, False])
def test_read_flag_survives_restart_and_conflicting_retries(result_stack, flag):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = {**_wire(dispatch_id, "read text"), "content_is_image": flag}
            accepted = await _post(system, wire)
            assert accepted.status_code == 200, accepted.json()
            row = await system.queue.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id)
            assert row["content_is_image"] is flag
            assert _attempts(system)[0]["content_is_image"] == int(flag)
        with result_stack() as system:
            replay = await _post(system, wire)
            assert replay.status_code == 200, replay.json()
            row = await system.queue.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id)
            assert row["content_is_image"] is flag
            assert await system.queue.get_oracle_mesh_dispatch_for_owner(user_id="other-owner", dispatch_id=dispatch_id) is None
            for changed in ({**wire, "content_is_image": not flag}, _wire(dispatch_id, "read text")):
                conflict = await _post(system, changed)
                assert conflict.status_code == 409, conflict.json()
                assert conflict.json()["error"]["code"] == "oracle_mesh_result_fingerprint_mismatch"
    asyncio.run(scenario())


@pytest.mark.parametrize("bad", [None, 0, 1, "true", [], {}])
def test_non_boolean_flag_is_rejected_before_consumption(result_stack, bad):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = _wire(dispatch_id, "read text")
            response = await _post(system, {**wire, "content_is_image": bad})
            assert response.status_code == 400
            assert _attempts(system) == []
            assert (await _post(system, wire)).status_code == 200
    asyncio.run(scenario())


def test_non_read_flag_is_rejected_before_consumption(result_stack):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="command")
            wire = _wire(dispatch_id, "output")
            assert (await _post(system, {**wire, "content_is_image": False})).status_code == 400
            assert _attempts(system) == []
            assert (await _post(system, wire)).status_code == 200
    asyncio.run(scenario())


def test_legacy_absence_fingerprint_and_changed_retry(result_stack):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = _wire(dispatch_id, "read text")
            assert (await _post(system, wire)).status_code == 200
            row = await system.queue.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id)
            assert "content_is_image" not in row
            [attempt] = _attempts(system)
            legacy = [wire["content_sha256"], wire["content_bytes"], "exited", 0, None]
            assert attempt["fingerprint"] == hashlib.sha256(json.dumps(legacy, separators=(",", ":")).encode()).hexdigest()
            assert attempt["content_is_image"] is None
            for flag in (True, False):
                response = await _post(system, {**wire, "content_is_image": flag})
                assert response.status_code == 409
                assert response.json()["error"]["code"] == "oracle_mesh_result_fingerprint_mismatch"
    asyncio.run(scenario())


def test_legacy_pin_cannot_accept_absence_after_boolean(result_stack):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = {**_wire(dispatch_id, "read text"), "content_is_image": True}
            assert (await _post(system, wire)).status_code == 200
            assert await system.queue.record_oracle_mesh_first_result(
                dispatch_id=dispatch_id, content_sha256=wire["content_sha256"],
                content_bytes=wire["content_bytes"], termination="exited", exit_code=0,
            ) is False
    asyncio.run(scenario())


def test_old_store_fails_closed_without_consuming_flag(result_stack):
    class LegacyStore:
        def __init__(self, inner):
            self.inner = inner
            self.consumed = False

        def __getattr__(self, name):
            if name.startswith("_") or name in {
                "supports_oracle_mesh_image_receipts", "consume_oracle_mesh_image_receipt",
            }:
                raise AttributeError(name)
            return getattr(self.inner, name)

        async def consume_oracle_mesh_dispatch(self, **fields):
            self.consumed = True
            return await self.inner.consume_oracle_mesh_dispatch(**fields)

    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            legacy = LegacyStore(system.chat.state.history_store)
            system.chat.state.history_store = legacy
            wire = {**_wire(dispatch_id, "read text"), "content_is_image": True}
            response = await _post(system, wire)
            assert response.status_code == 503
            assert not legacy.consumed
            assert _attempts(system) == []
    asyncio.run(scenario())


@pytest.mark.parametrize("flag", [True, False])
def test_receipt_fails_closed_when_backend_drops_flag(flag):
    from app.oracle_mesh_result_receipt import receive_result_attempt

    class OldReceiptStore:
        async def consume_oracle_mesh_dispatch(self, **kwargs):
            return {"claim": "first", "finished_at": None}

    async def scenario():
        wire = {**_wire("dispatch", "output"), "content_is_image": flag}
        response, attempt, _ = await receive_result_attempt(
            OldReceiptStore(), wire, {"summary": "ok", "desktop_blob": None, "desktop_note": None})
        assert response.status_code == 503
        assert attempt is None
    asyncio.run(scenario())


def test_migration_upgrades_existing_queue_and_chat_rows(result_stack):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = _wire(dispatch_id, "legacy output")
            assert (await _post(system, wire)).status_code == 200
            before = _attempts(system)[0]["fingerprint"]
            for table in ("oracle_mesh_dispatch", "oracle_mesh_result_attempts"):
                system.db.execute(f"ALTER TABLE {table} DROP COLUMN content_is_image")
            if system.db is not system.chat_db:
                system.db.execute("DELETE FROM queue_schema_applied WHERE name=?", ("170_oracle_mesh_content_is_image.sql",))
            else:
                from pathlib import Path
                migration = Path(__file__).resolve().parents[2] / "padiem-chat/migrations/170_oracle_mesh_content_is_image.sql"
                system.db.executescript(migration.read_text(encoding="utf-8"))
        with result_stack() as system:
            assert _attempts(system)[0]["fingerprint"] == before
            assert _attempts(system)[0]["content_is_image"] is None
            assert (await _post(system, wire)).status_code == 200
            assert (await _post(system, {**wire, "content_is_image": False})).status_code == 409
    asyncio.run(scenario())


def test_historical_read_does_not_replace_current_flag(result_stack):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            system.db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", ("2026-01-01T00:00:00Z", dispatch_id))
            assert await system.queue.claim_oracle_mesh_dispatch(
                dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"newer-attempt").hexdigest())
            current = {**_wire(dispatch_id, "new", nonce="newer-attempt"), "content_is_image": False}
            old = {**_wire(dispatch_id, "old"), "content_is_image": True}
            assert (await _post(system, current)).status_code == 200
            first = await _post(system, old)
            assert first.status_code == 200 and first.json()["status"] == "historical"
            assert (await _post(system, old)).json()["receiptId"] == first.json()["receiptId"]
            assert (await _post(system, {**old, "content_is_image": False})).status_code == 409
            row = await system.queue.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id)
            assert row["content_is_image"] is False
            attempts = {a["disposition"]: a["content_is_image"] for a in _attempts(system)}
            assert attempts == {"current": 0, "history": 1}
    asyncio.run(scenario())


def test_competing_image_flags_pin_one_value(result_stack):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = _wire(dispatch_id, "same output")
            results = await asyncio.gather(*(_post(system, {**wire, "content_is_image": flag}) for flag in (True, False)))
            assert sorted(r.status_code for r in results) == [200, 409]
            flag = results[0].status_code == 200
            row = await system.queue.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id)
            assert row["content_is_image"] is flag
            assert _attempts(system)[0]["content_is_image"] == int(flag)
    asyncio.run(scenario())


def test_flag_remains_pinned_after_storage_failure(result_stack, monkeypatch):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = {**_wire(dispatch_id, "pending output"), "content_is_image": False}
            async def fail(*args, **kwargs):
                raise OSError("injected storage failure")
            with monkeypatch.context() as patch:
                patch.setattr(system.bucket, "put", fail)
                assert (await _post(system, wire)).status_code == 503
            assert _attempts(system)[0]["content_is_image"] == 0
        with result_stack() as system:
            assert (await _post(system, {**wire, "content_is_image": True})).status_code == 409
            assert (await _post(system, wire)).status_code == 200
            row = await system.queue.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id)
            assert row["content_is_image"] is False
    asyncio.run(scenario())
