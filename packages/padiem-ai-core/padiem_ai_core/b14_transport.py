from __future__ import annotations

import asyncio
from dataclasses import dataclass
import inspect
import json
from typing import Any, Mapping, Protocol

import httpx


@dataclass(frozen=True, slots=True)
class B14TransportResponse:
    status_code: int
    body: bytes

    def __post_init__(self) -> None:
        if isinstance(self.status_code, bool) or not isinstance(self.status_code, int):
            raise ValueError("status_code must be an integer")
        if not 100 <= self.status_code <= 599:
            raise ValueError("status_code must be a valid HTTP status")
        if not isinstance(self.body, (bytes, bytearray)):
            raise ValueError("body must be bytes")
        object.__setattr__(self, "body", bytes(self.body))


class B14Transport(Protocol):
    async def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: Mapping[str, str] | None = None,
    ) -> B14TransportResponse: ...


def _accepts_headers(post_json: Any) -> bool:
    """True when a transport implementation can receive attribution headers.

    Transports written before attribution forwarding keep their two-argument
    shape and stay callable; only implementations that declare a third
    parameter (or **kwargs) are handed the headers.
    """
    try:
        parameters = list(inspect.signature(post_json).parameters.values())
    except (TypeError, ValueError):
        return False
    return any(p.name == "headers" for p in parameters) or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters
    )


class B14PostJSONTransport(httpx.AsyncBaseTransport):
    """Bridge a product-neutral post_json transport into Core's HTTP execution path.

    Business 14 status classification, response-size enforcement, JSON parsing and
    route metadata parsing remain owned by B14ExecutionClient. This adapter only
    translates the transport boundary and never retries.
    """

    def __init__(self, transport: B14Transport, *, timeout_seconds: float = 600.0) -> None:
        if transport is None:
            raise ValueError("transport is required")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 1 <= float(timeout_seconds) <= 3600
        ):
            raise ValueError("timeout_seconds must be between 1 and 3600")
        self._transport = transport
        self._accepts_headers = _accepts_headers(getattr(transport, "post_json", None))
        self._timeout_seconds = float(timeout_seconds)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            body = await request.aread()
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise httpx.TransportError("invalid Core request payload", request=request) from exc
        if not isinstance(payload, dict):
            raise httpx.TransportError("invalid Core request payload", request=request)

        # Forward only the fixed attribution headers the execution client
        # declared; nothing else from the HTTP request crosses this bridge.
        attribution = {
            name: request.headers[name]
            for name in ("x-padiem-client-app", "x-padiem-product")
            if request.headers.get(name)
        }
        try:
            if attribution and self._accepts_headers:
                awaitable = self._transport.post_json(
                    str(request.url), payload, headers=attribution
                )
            else:
                awaitable = self._transport.post_json(str(request.url), payload)
            response = await asyncio.wait_for(
                awaitable,
                timeout=self._timeout_seconds,
            )
        except TimeoutError as exc:
            raise httpx.ReadTimeout("B14 transport timed out", request=request) from exc
        except httpx.HTTPError:
            raise
        except Exception as exc:
            raise httpx.TransportError("B14 transport unavailable", request=request) from exc

        if not isinstance(response, B14TransportResponse):
            raise httpx.TransportError("invalid B14 transport response", request=request)
        return httpx.Response(
            status_code=response.status_code,
            content=response.body,
            request=request,
        )
