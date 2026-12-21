"""#10034: lease renewal, attachment claim check and first-turn grant settle
failures no longer pass silently.

Each site keeps its normal path unchanged. A failure is recorded with
kind and place only; a failure that would change the user's result also
takes the smallest safe action:

* ``claw_routes._renew_claw_execute_claim``: a transient failure is retried
  on the next interval while the last confirmed lease still covers the
  execute. When the claim is no longer ours, or the next renewal cannot
  happen before the confirmed lease ends, the running execute is cancelled
  and the existing 503 ``idempotency_unavailable`` reply is returned.
* ``chat_attachment_links.attachment_claimed``: a read failure is retried
  once; if it still fails the attachment is treated as claimed (True) and
  logged, so the turn is refused as expired instead of using a maybe-purged
  attachment. An older schema without ``purging_at`` still answers False.
* ``claw_first_turn_authority.fail_first_turn_grant``: the settle is retried
  once and also fails a still-reserved grant (no dispatch could have
  happened before its claim). A persistent failure is logged and left for
  the existing 600-second expiry path, never dispatching twice.
"""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from starlette.responses import JSONResponse

from app import chat_attachment_links as links
from app import claw_first_turn_authority as grant
from app import claw_routes as claw
from app.claw_execute_receipt_store import RECEIPT_CLAIMED, ReceiptClaim
from _support.swallowed_failure_evidence import (
    BODY,
    assert_silent,
    only_entry,
    records,
)

USER = "usr_" + "a" * 32
SUBJECT = "sub_" + "b" * 32
ATTACHMENT = "file_" + "1" * 32
KEY = "claw-10034-batch4-key"

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fresh_cache():
    claw.reset_claw_execute_idempotency()
    yield
    claw.reset_claw_execute_idempotency()


# --- 1. claw_routes execution lease renewal -----------------------------------------

class _ReceiptStore:
    def __init__(self, extends):
        self.extends = list(extends)
        self.extend_calls = 0
        self.completed = []
        self.released = []

    async def extend(self, uid, key, claim_id):
        self.extend_calls += 1
        action = self.extends.pop(0) if self.extends else True
        if isinstance(action, BaseException):
            raise action
        return action

    async def complete(self, uid, key, claim_id, **kwargs):
        self.completed.append((uid, key, claim_id, kwargs))
        return True

    async def release(self, uid, key, claim_id):
        self.released.append((uid, key, claim_id))


def _request():
    return SimpleNamespace(
        headers={"idempotency-key": KEY},
        app=SimpleNamespace(state=SimpleNamespace()),
        state=SimpleNamespace(),
    )


def _wire_claim(monkeypatch, store):
    async def claim(request, uid, key):
        return store, ReceiptClaim(RECEIPT_CLAIMED, claim_id="claim-1")

    monkeypatch.setattr(claw, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw, "current_user_id", lambda request: USER)
    monkeypatch.setattr(claw, "_claim_claw_execute_receipt", claim)


async def _wait_until(predicate, timeout=1.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition was not met before timeout")
        await asyncio.sleep(0.005)


async def test_lease_renewal_success_keeps_same_reply_and_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(claw, "LEASE_RENEW_SECONDS", 0.01)
    monkeypatch.setattr(claw, "PENDING_LEASE_SECONDS", 1.0)
    store = _ReceiptStore([True])
    _wire_claim(monkeypatch, store)
    release = asyncio.Event()

    async def handler(request):
        await release.wait()
        return JSONResponse({"ok": True, "unchanged": True})

    wrapped = claw._idempotent_claw_execute(handler)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        pending = asyncio.create_task(wrapped(_request()))
        await _wait_until(lambda: store.extend_calls >= 2)
        release.set()
        response = await asyncio.wait_for(pending, timeout=1)
    assert response.status_code == 200
    assert json.loads(response.body) == {"ok": True, "unchanged": True}
    assert len(store.completed) == 1
    assert_silent(caplog, log)


async def test_lease_renewal_transient_failure_logs_retries_and_succeeds(monkeypatch, caplog):
    monkeypatch.setattr(claw, "LEASE_RENEW_SECONDS", 0.01)
    monkeypatch.setattr(claw, "PENDING_LEASE_SECONDS", 1.0)
    store = _ReceiptStore([RuntimeError(BODY), True])
    _wire_claim(monkeypatch, store)
    release = asyncio.Event()

    async def handler(request):
        await release.wait()
        return JSONResponse({"ok": True})

    wrapped = claw._idempotent_claw_execute(handler)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        pending = asyncio.create_task(wrapped(_request()))
        await _wait_until(lambda: store.extend_calls >= 2)
        release.set()
        response = await asyncio.wait_for(pending, timeout=1)
    assert response.status_code == 200 and json.loads(response.body) == {"ok": True}
    assert len(store.completed) == 1
    entry = only_entry(
        caplog, log, event="claw_routes", stage="renew_claw_execute_claim")
    assert entry["at"].endswith(":extend")


async def test_lease_renewal_persistent_failure_cancels_execute_before_lease_lapses(
        monkeypatch, caplog):
    monkeypatch.setattr(claw, "LEASE_RENEW_SECONDS", 0.01)
    monkeypatch.setattr(claw, "PENDING_LEASE_SECONDS", 0.03)
    store = _ReceiptStore([RuntimeError(BODY), RuntimeError(BODY), RuntimeError(BODY)])
    _wire_claim(monkeypatch, store)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(request):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    wrapped = claw._idempotent_claw_execute(handler)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await asyncio.wait_for(wrapped(_request()), timeout=1)
    assert started.is_set() and cancelled.is_set()
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "idempotency_unavailable"
    assert store.completed == []
    warnings = [
        entry for entry in records(caplog, log)
        if json.loads(entry.getMessage())["stage"] == "renew_claw_execute_claim"
    ]
    assert len(warnings) >= 1
    payload = json.loads(warnings[0].getMessage())
    assert payload["event"] == "claw_routes" and payload["exception"] == "RuntimeError"
    assert BODY not in warnings[0].getMessage()
    assert len(store.released) == 1


async def test_lease_lost_by_extend_false_cancels_execute_with_same_error_shape(
        monkeypatch, caplog):
    monkeypatch.setattr(claw, "LEASE_RENEW_SECONDS", 0.01)
    monkeypatch.setattr(claw, "PENDING_LEASE_SECONDS", 1.0)
    store = _ReceiptStore([False])
    _wire_claim(monkeypatch, store)
    cancelled = asyncio.Event()

    async def handler(request):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    wrapped = claw._idempotent_claw_execute(handler)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await asyncio.wait_for(wrapped(_request()), timeout=1)
    assert cancelled.is_set()
    assert response.status_code == 503
    assert json.loads(response.body) == {"ok": False, "error": {
        "code": "idempotency_unavailable",
        "message": "실행 요청을 지금 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    }}
    assert_silent(caplog, log)


# --- 2. chat_attachment_links.attachment_claimed ------------------------------------

class _AttachmentBinding:
    def __init__(self, actions):
        self.actions = list(actions)
        self.calls = 0

    def prepare(self, sql):
        assert "purging_at IS NOT NULL" in sql
        return self

    def bind(self, *values):
        assert values == (ATTACHMENT, USER)
        return self

    async def run(self):
        self.calls += 1
        action = self.actions.pop(0)
        if isinstance(action, BaseException):
            raise action
        return action


async def test_attachment_claim_success_answered_and_unclaimed_are_silent(caplog):
    log = links._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        claimed = await links.attachment_claimed(
            _AttachmentBinding([{"results": [{"claimed": 1}]}]), USER, ATTACHMENT)
        unclaimed = await links.attachment_claimed(
            _AttachmentBinding([{"results": []}]), USER, ATTACHMENT)
    assert claimed is True and unclaimed is False
    assert_silent(caplog, log)


async def test_attachment_claim_missing_column_stays_unclaimed_and_silent(caplog):
    binding = _AttachmentBinding([RuntimeError("no such column: purging_at")])
    log = links._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await links.attachment_claimed(binding, USER, ATTACHMENT)
    assert result is False and binding.calls == 1
    assert_silent(caplog, log)


async def test_attachment_claim_read_failure_retries_once_then_succeeds(caplog):
    binding = _AttachmentBinding([
        RuntimeError(BODY), {"results": [{"claimed": 1}]},
    ])
    log = links._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await links.attachment_claimed(binding, USER, ATTACHMENT)
    assert result is True and binding.calls == 2
    assert_silent(caplog, log)


async def test_attachment_claim_persistent_read_failure_fails_closed_and_logs(caplog):
    binding = _AttachmentBinding([RuntimeError(BODY), RuntimeError(BODY)])
    log = links._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await links.attachment_claimed(binding, USER, ATTACHMENT)
    assert result is True and binding.calls == 2
    entry = only_entry(
        caplog, log, event="chat_attachment_links", stage="attachment_claimed")
    assert entry["at"].endswith(":run")


# --- 3. claw_first_turn_authority.fail_first_turn_grant ------------------------------

class _GrantStore:
    def __init__(self, actions):
        self.actions = list(actions)
        self.calls = []

    async def settle(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        action = self.actions.pop(0)
        if isinstance(action, BaseException):
            raise action
        return action


def _grant_request(store):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        claw_first_turn_grant_store=store)))


def _context():
    return SimpleNamespace(grant_id="cg_" + "1" * 32, user_id=USER)


async def test_fail_grant_success_fails_reserved_and_active_silently(caplog):
    store = _GrantStore([{"id": "cg"}])
    request = _grant_request(store)
    log = grant._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await grant.fail_first_turn_grant(request, _context())
    assert len(store.calls) == 1
    args, kwargs = store.calls[0]
    assert args[0] == "cg_" + "1" * 32 and args[1] == USER
    assert args[2] == grant.STATE_FAILED
    assert kwargs["from_states"] == (grant.STATE_RESERVED, grant.STATE_ACTIVE)
    assert_silent(caplog, log)


async def test_fail_grant_reserved_grant_in_real_store_becomes_failed(caplog):
    real_store = grant.InMemoryFirstTurnGrantStore()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        claw_first_turn_grant_enabled=True,
        claw_first_turn_grant_store=real_store,
    )))
    context = await grant.reserve_first_turn_grant(
        request, user_id=USER, subject_id=SUBJECT, tenant_id="tenant_test",
        route_scope="claw_general_execute")
    assert real_store._rows[context.grant_id]["state"] == grant.STATE_RESERVED
    log = grant._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await grant.fail_first_turn_grant(request, context)
    assert real_store._rows[context.grant_id]["state"] == grant.STATE_FAILED
    assert_silent(caplog, log)


async def test_fail_grant_transient_settle_failure_retries_once_and_succeeds(caplog):
    store = _GrantStore([RuntimeError(BODY), {"id": "cg"}])
    request = _grant_request(store)
    log = grant._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await grant.fail_first_turn_grant(request, _context())
    assert len(store.calls) == 2
    assert_silent(caplog, log)


async def test_fail_grant_persistent_settle_failure_logs_once_without_raising(caplog):
    store = _GrantStore([RuntimeError(BODY), RuntimeError(BODY)])
    request = _grant_request(store)
    log = grant._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await grant.fail_first_turn_grant(request, _context())
    assert len(store.calls) == 2
    entry = only_entry(
        caplog, log, event="claw_first_turn_authority",
        stage="fail_first_turn_grant")
    assert entry["at"].endswith(":settle")
