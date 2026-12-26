"""Usage receipts the host writes down before the answer leaves, and sends behind it.

A receipt used to be sent while the member waited for an answer that was already finished. Here it is
committed to the Engine's own database first and sent by one background task afterwards:

* The row is there before the answer is, so a host that dies right after answering sends it at its next
  start. It is removed only when the authority has accepted it.
* Sending twice cannot count twice. The receipt's ids come from its reservation and outcome, and the
  authority answers the same bytes with the event it already has.

It uses the existing idempotency table under a name no caller can have: ``reserved`` is a receipt still to
be sent, ``aborted`` one the authority refused for good and that is kept to be looked at. Only the CPython
host has a process that outlives a request, so only the host composes this; without it the caller waits.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import contextlib
from contextvars import Context
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from typing import Any

from app.control_plane_trust_client import CloudflareControlPlaneTrustClient, ControlPlaneTrustClientError
from app.execution_admission import ExecutionAdmissionError
from app.swallowed_failure_log import log_swallowed_failure
from app.tenant_auth import UsageReceipt, send_usage_event

LOG = logging.getLogger("padiem_ai_engine.engine_timing")
BINDING_NAME = "USAGE_RECEIPT_OUTBOX"
#: Not an application id: no registered caller can name it, so no replay reads these rows.
_OWNER = "p01-usage-receipt"
_TABLE = "padiem_engine_idempotency"
#: The column is required. Nothing deletes a receipt because of its age.
_KEPT_FOR = timedelta(days=365)
_BATCH = 50
RETRY_SECONDS = (1.0, 5.0, 30.0, 300.0)
#: The authority read the receipt and will never take it. Anything else is asked again.
_REFUSED_FOR_GOOD = frozenset({
    "usage_event_conflict", "invalid_engine_usage_event", "invalid_engine_admission_authority",
    "usage_receipt_rejected", "entitlement_request_mismatch",
})


class UsageReceiptOutbox:
    def __init__(self, database: Any, send: Callable[[Mapping[str, Any]], Awaitable[Any]]) -> None:
        self._database, self._send = database, send
        self._task: asyncio.Task[None] | None = None
        self._more: asyncio.Event | None = None

    @classmethod
    def for_binding(cls, database: Any, binding: Any) -> "UsageReceiptOutbox":
        client = CloudflareControlPlaneTrustClient(binding)
        return cls(database, lambda event: send_usage_event(client, event))

    async def keep(self, receipt: UsageReceipt) -> bool:
        """Commit one receipt and let it be sent. False: it is not written, the caller has to send it."""
        event = json.dumps(receipt.to_public_dict(), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        now = datetime.now(timezone.utc)
        try:
            await self._run(
                f"INSERT OR IGNORE INTO {_TABLE} (app_id,idempotency_key,request_fingerprint,state,"
                "result_json,created_at,updated_at,expires_at) VALUES (?,?,?,?,?,?,?,?)",
                _OWNER, receipt.idempotency_key, hashlib.sha256(event.encode()).hexdigest(), "reserved",
                event, now.isoformat(), now.isoformat(), (now + _KEPT_FOR).isoformat())
        except Exception as exc:
            log_swallowed_failure(LOG, event="usage_receipt_outbox", stage="keep", exc=exc)
            return False
        self.start()
        return True

    def start(self) -> None:
        """Send what waits. One task sends at a time; called again, it looks once more before it ends."""
        if self._task is None or self._task.done():
            self._more = asyncio.Event()
            # Its own context: this work belongs to no request.
            self._task = asyncio.get_running_loop().create_task(self._deliver(), context=Context())
        else:
            assert self._more is not None
            self._more.set()

    async def aclose(self) -> None:
        """Stop sending. What was not accepted stays written down for the next start."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self, sql: str, *params: Any) -> Any:
        return await self._database.prepare(sql).bind(*params).run()

    async def _deliver(self) -> None:
        more, failures = self._more, 0
        assert more is not None
        while True:
            more.clear()
            try:
                sent = await self._send_waiting()
            except Exception as exc:
                log_swallowed_failure(LOG, event="usage_receipt_outbox", stage="send", exc=exc)
                sent = False
            if sent:
                failures = 0
                if not more.is_set():
                    return
                continue
            delay = RETRY_SECONDS[min(failures, len(RETRY_SECONDS) - 1)]
            failures += 1
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(more.wait(), delay)

    async def _send_waiting(self) -> bool:
        """Send every waiting receipt, oldest first. An unreachable authority ends it by raising."""
        while True:
            found = await self._database.prepare(
                f"SELECT idempotency_key,result_json FROM {_TABLE} WHERE app_id=? AND state='reserved' "
                "ORDER BY created_at LIMIT ?").bind(_OWNER, _BATCH).all()
            rows = found["results"]
            for row in rows:
                await self._send_one(row["idempotency_key"], json.loads(row["result_json"]))
            if len(rows) < _BATCH:
                return True

    async def _send_one(self, key: str, event: Mapping[str, Any]) -> None:
        try:
            await self._send(event)
        except (ControlPlaneTrustClientError, ExecutionAdmissionError) as exc:
            if exc.code not in _REFUSED_FOR_GOOD:
                raise
            LOG.error("usage_receipt outcome=refused code=%s", exc.code)
            await self._run(
                f"UPDATE {_TABLE} SET state='aborted',updated_at=? WHERE app_id=? AND idempotency_key=?",
                datetime.now(timezone.utc).isoformat(), _OWNER, key)
            return
        await self._run(f"DELETE FROM {_TABLE} WHERE app_id=? AND idempotency_key=?", _OWNER, key)


__all__ = ["BINDING_NAME", "RETRY_SECONDS", "UsageReceiptOutbox"]
