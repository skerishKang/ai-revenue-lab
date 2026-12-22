"""Read the model server's grade order through the existing caller proof (#10261).

The grade order has one authority: the model server's stored order written by
the owner console. Chat never reads the model server's data folder; it asks the
model server over the same server-to-server lanes the slot board already uses
(the ``B14_SERVICE`` binding in the Worker and the configured origin on the
CPython host), over the same HMAC proof.

Every failure is a closed code: an unconfigured origin, an absent proof secret,
an unreachable server and a refused or malformed answer stay distinguishable.
"""

from __future__ import annotations

import json
from typing import Any

from .b14_service_proof import MIN_PROOF_SECRET_LENGTH, service_proof_headers
from .model_admin_source_limits import current_limits

B14_TIER_ORDER_PATH = "/api/pilot/v1/admin/model-order"
RESPONSE_BODY_AT_MOST = 512 * 1024

UNAVAILABLE = "b14_tier_order_unconfigured"
PROOF_UNCONFIGURED = "b14_tier_order_proof_unconfigured"
UNREACHABLE = "b14_tier_order_unreachable"
REFUSED = "b14_tier_order_refused"
INVALID = "b14_tier_order_invalid_response"


class TierOrderUnavailable(RuntimeError):
    """A closed diagnostic code; no URL, proof, body or credential."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _proof_headers(secret: str | None) -> dict[str, str]:
    if not isinstance(secret, str) or len(secret) < MIN_PROOF_SECRET_LENGTH:
        raise TierOrderUnavailable(PROOF_UNCONFIGURED)
    return {"Accept": "application/json", **service_proof_headers(secret, b"")}


def _parse(body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception:
        raise TierOrderUnavailable(INVALID) from None
    if not isinstance(payload, dict):
        raise TierOrderUnavailable(INVALID)
    return payload


class HttpsTierOrderSource:
    """CPython host: the configured model-server origin over HTTPS."""

    def __init__(self, origin: str | None, proof_secret: str | None, *, client: Any = None):
        self._origin = str(origin or "").strip().rstrip("/")
        self._secret = proof_secret
        self._client = client

    async def fetch(self) -> dict[str, Any]:
        if not self._origin:
            raise TierOrderUnavailable(UNAVAILABLE)
        headers = _proof_headers(self._secret)
        import httpx

        timeout = current_limits.get().slot_status_seconds
        owned = self._client is None
        client = self._client or httpx.AsyncClient(
            timeout=timeout, follow_redirects=False,
        )
        raw = bytearray()
        try:
            async with client.stream("GET", self._origin + B14_TIER_ORDER_PATH,
                                     headers=headers) as response:
                if response.status_code != 200:
                    raise TierOrderUnavailable(REFUSED)
                async for chunk in response.aiter_bytes():
                    if len(raw) + len(chunk) > RESPONSE_BODY_AT_MOST:
                        raise TierOrderUnavailable(INVALID)
                    raw.extend(chunk)
        except TierOrderUnavailable:
            raise
        except Exception:
            raise TierOrderUnavailable(UNREACHABLE) from None
        finally:
            if owned:
                await client.aclose()
        return _parse(bytes(raw))


class ServiceBindingTierOrderSource:
    """Worker: the deployment's ``B14_SERVICE`` binding."""

    def __init__(self, binding: Any, proof_secret: str | None):
        if binding is None:
            raise ValueError("B14 service binding is required")
        self._binding = binding
        self._secret = proof_secret

    async def fetch(self) -> dict[str, Any]:
        headers = _proof_headers(self._secret)
        from workers import Request

        from .service_binding_response import (
            ServiceBindingResponseError,
            ServiceBindingResponseTooLarge,
            read_bounded_service_binding_body,
        )

        try:
            request = Request(
                "https://b14.internal" + B14_TIER_ORDER_PATH,
                method="GET",
                headers=headers,
            )
            response = await self._binding.fetch(request.js_object)
        except Exception:
            raise TierOrderUnavailable(UNREACHABLE) from None
        if int(getattr(response, "status", 0)) != 200:
            raise TierOrderUnavailable(REFUSED)
        try:
            body = await read_bounded_service_binding_body(
                response, max_bytes=RESPONSE_BODY_AT_MOST,
            )
        except ServiceBindingResponseTooLarge:
            raise TierOrderUnavailable(INVALID) from None
        except ServiceBindingResponseError:
            raise TierOrderUnavailable(UNREACHABLE) from None
        return _parse(body)
