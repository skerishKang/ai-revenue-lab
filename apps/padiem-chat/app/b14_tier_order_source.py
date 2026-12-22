"""Read the model server's grade order through the existing caller proof (#10261).

The grade order has one authority: the model server's stored order written by
the owner console. Chat never reads the model server's data folder; it asks the
model server over the same server-to-server lanes the slot board already uses
(the ``B14_SERVICE`` binding in the Worker and the configured origin on the
CPython host), over the same HMAC proof.

Chat reads only each grade's effective order (no history, no defaults). The
whole read waits at most one second; a slower or unreachable server leaves the
caller with the last good order it already had.

Every failure is a closed code: an unconfigured origin, an absent proof secret,
an unreachable server and a refused or malformed answer stay distinguishable.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from .b14_model_ops_source import MAX_RESPONSE_BYTES
from .b14_service_proof import MIN_PROOF_SECRET_LENGTH, service_proof_headers

B14_TIER_ORDER_PATH = "/api/pilot/v1/admin/model-order/effective"
ORDER_READ_TIMEOUT_SECONDS = 1.0  # tier-limit-keep: 4 순서를 읽지 못하면 1초 뒤 마지막으로 받은 순서로 답한다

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
    """CPython host: the configured model-server origin over HTTPS.

    One HTTP client is created lazily and reused for every read, so a chat turn
    never pays for a new connection setup.
    """

    def __init__(self, origin: str | None, proof_secret: str | None, *, client: Any = None):
        self._origin = str(origin or "").strip().rstrip("/")
        self._secret = proof_secret
        self._client = client
        self._owned = None

    def _http_client(self):
        if self._client is not None:
            return self._client
        if self._owned is None or self._owned.is_closed:
            import httpx

            self._owned = httpx.AsyncClient(
                timeout=ORDER_READ_TIMEOUT_SECONDS, follow_redirects=False,
            )
        return self._owned

    async def aclose(self) -> None:
        if self._owned is not None:
            await self._owned.aclose()
            self._owned = None

    async def _fetch_once(self, headers: dict[str, str]) -> dict[str, Any]:
        client = self._http_client()
        raw = bytearray()
        async with client.stream("GET", self._origin + B14_TIER_ORDER_PATH,
                                 headers=headers) as response:
            if response.status_code != 200:
                raise TierOrderUnavailable(REFUSED)
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise TierOrderUnavailable(INVALID)
                raw.extend(chunk)
        return _parse(bytes(raw))

    async def fetch(self) -> dict[str, Any]:
        if not self._origin:
            raise TierOrderUnavailable(UNAVAILABLE)
        headers = _proof_headers(self._secret)
        try:
            return await asyncio.wait_for(
                self._fetch_once(headers), timeout=ORDER_READ_TIMEOUT_SECONDS,
            )
        except TierOrderUnavailable:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            raise TierOrderUnavailable(UNREACHABLE) from None
        except Exception:
            raise TierOrderUnavailable(UNREACHABLE) from None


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

        async def _call() -> dict[str, Any]:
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
                    response, max_bytes=MAX_RESPONSE_BYTES,
                )
            except ServiceBindingResponseTooLarge:
                raise TierOrderUnavailable(INVALID) from None
            except ServiceBindingResponseError:
                raise TierOrderUnavailable(UNREACHABLE) from None
            return _parse(body)

        try:
            return await asyncio.wait_for(_call(), timeout=ORDER_READ_TIMEOUT_SECONDS)
        except TierOrderUnavailable:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            raise TierOrderUnavailable(UNREACHABLE) from None
        except Exception:
            raise TierOrderUnavailable(UNREACHABLE) from None
