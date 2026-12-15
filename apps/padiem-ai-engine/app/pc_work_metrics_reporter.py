"""Report finished PC work to B14 by default, or start and finish to Chat.

Uses the same pinned B14 transport and service proof as model execution. The
small retry window covers B14's existing deferred ledger write; no new queue,
storage or provider call is created, and delivery never changes the PC answer.

A turn that made no model call cannot have a ledger row to attach to (an MCP
pc_* turn produces none), so its report is skipped outright with one journal
line instead of burning the whole delivery window on guaranteed 409s (#6954).
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx

PC_WORK_METRICS_PATH = "/api/pilot/v1/internal/pc-turn-metrics"
# B14 deferred_writes.WRITE_TIMEOUT_SECONDS is also five seconds. This bounds
# telemetry delivery only; it is not a PC-command or model execution deadline.
DELIVERY_SECONDS = 5.0
# #6954: a fixed 50 ms retry sent ~100 pointless requests per turn while B14
# kept answering 409 ledger_pending. Back off instead; the delivery window
# still caps everything at five seconds.
RETRY_BACKOFF_SECONDS = (0.25, 0.5, 1.0, 2.0)
logger = logging.getLogger(__name__)


class PcWorkMetricsReporter:
    def __init__(self, *, transport, base_url, delivery_seconds=DELIVERY_SECONDS):
        self._transport = transport
        self._url = base_url.rstrip("/") + PC_WORK_METRICS_PATH
        self._delivery_seconds = delivery_seconds

    def _headers(self, body):
        return {"Content-Type": "application/json"}

    async def _post(self, body, headers):
        response = await self._transport.handle_async_request(httpx.Request(
            "POST", self._url, content=body, headers=headers,
        ))
        try:
            return response.status_code, json.loads(await response.aread())
        finally:
            await response.aclose()

    async def __call__(self, payload):
        metrics = payload.get("metrics") if isinstance(payload, dict) else None
        if not isinstance(metrics, dict) or metrics.get("model_calls", 0) == 0:
            # No model execution in this turn means no ledger row can ever
            # exist for the report to attach to. Skip the delivery instead of
            # retrying a guaranteed 409 through the whole window (#6954).
            logger.warning("pc_work_metrics_delivery status=skipped_no_model_call")
            return "skipped_no_model_call"
        return await self._deliver(payload)

    async def _deliver(self, payload, *, retry_pending=True):
        status = "unavailable"
        try:
            body = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()
            async with asyncio.timeout(self._delivery_seconds):
                # A retry belongs to the original account generation. Do not mint
                # a new proof when a completion is waiting for its start.
                headers = self._headers(body)
                retries = 0
                while True:
                    http_status, result = await self._post(body, headers)
                    if http_status == 200 and result.get("ok") is True:
                        status = "recorded"
                        break
                    error = result.get("error", {}) if isinstance(result, dict) else {}
                    code = error.get("code") if isinstance(error, dict) else None
                    if retry_pending and http_status == 409 and code == "ledger_pending":
                        waits = RETRY_BACKOFF_SECONDS
                        await asyncio.sleep(waits[min(retries, len(waits) - 1)])
                        retries += 1
                        continue
                    status = "conflict" if http_status == 409 else "unavailable"
                    break
        except asyncio.CancelledError:
            # Preserve cancellation semantics; the lifecycle owns its outcome.
            raise
        except Exception:
            # No response body, identity, provider reference or exception detail
            # may be echoed into operational logs.
            status = "unavailable"
        if status != "recorded":
            logger.warning("pc_work_metrics_delivery status=%s", status)
        return status


def reporter_for(env, *, transport, base_url, request_factory, proof_secret):
    """Select once per composition, never retry a delivery on the other service."""
    switch = getattr(env, "PADIEM_CHAT_PC_WORK_METRICS_ENABLED", None)
    if str(switch).strip().lower() not in {"1", "true", "on", "enabled"}:
        return PcWorkMetricsReporter(transport=transport, base_url=base_url)
    return ChatPcWorkMetricsReporter(
        getattr(env, "PADIEM_CHAT_SERVICE", None), request_factory, proof_secret,
        b14_binding=getattr(env, "B14_SERVICE", None),
    )


class ChatPcWorkMetricsReporter(PcWorkMetricsReporter):
    """Only the pre-bound Chat service may receive these signatures."""

    def __init__(self, service, request_factory, proof_secret, *, b14_binding=None):
        self._service = service
        self._request_factory = request_factory
        self._proof_secret = proof_secret
        self._b14_binding = b14_binding
        self._delivery_seconds = DELIVERY_SECONDS

    async def start(self, identity):
        return await self._deliver({**identity, "event": "start"}, retry_pending=False)

    async def __call__(self, payload):
        return await super().__call__({**payload, "event": "complete"})

    def _headers(self, body):
        from app.b14_service_proof import service_proof_headers

        secret = self._proof_secret
        if not secret and self._service is not None:
            # Only the CPython binding owns the private file and its permission checks.
            from app.local_runtime import LocalB14Binding

            if isinstance(self._b14_binding, LocalB14Binding):
                secret = self._b14_binding._proof_secret()
        return service_proof_headers(secret, body)

    async def _post(self, body, headers):
        if not headers or self._service is None:
            return 503, {}
        request = self._request_factory(
            "https://padiem-chat.internal/internal/chat/pc-turn-metrics",
            method="POST", body=body.decode("ascii"),
            headers={"Content-Type": "application/json", **headers},
        )
        response = await self._service.fetch(request.js_object)
        return int(response.status), json.loads(await response.text())
