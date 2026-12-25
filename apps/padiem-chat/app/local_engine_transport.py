"""CPython-host Engine transport for the P01 lane (#6356 follow-up, 2026-10-31).

On Cloudflare the P01 client travels a Service Binding
(``CloudflareEngineServiceTransport`` in ``worker_orchestration``). A native
CPython host has no bindings at all, so the tick's Engine gate could only report
``NOT_CONFIGURED reason=p01_engine_transport_unbound``.

This module is that missing transport and nothing more: one bounded
JSON-over-loopback-HTTP call to a co-located Engine, over the same closed path
allowlist and the same byte limits the Worker transport enforces. The client
still builds every URL from ``ENGINE_INTERNAL_ORIGIN``; only the origin the
socket connects to is the configured loopback origin, so no caller can widen
the target.

NDJSON streaming exists only for the two closed paths in ``STREAM_PATHS``.
Deliberately absent: retries, redirect following and any non-loopback target. A
host transport that guesses at those would be a second Engine protocol, not a
host stand-in for the existing one.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from urllib.parse import urlparse
from time import perf_counter
from .request_timing import record_duration

import httpx

from padiem_ai_core.b14_multimodal import MAX_B14_IMAGE_BYTES
from padiem_ai_engine_client import (
    ENGINE_DOCUMENT_ADMISSION_PATH,
    ENGINE_HEALTH_PATH,
    ENGINE_INTERNAL_ORIGIN,
    ENGINE_MULTIMODAL_ATTACHMENTS_PATH,
    ENGINE_ORCHESTRATE_CANCEL_PATH,
    ENGINE_ORCHESTRATE_PATH,
    ENGINE_ORCHESTRATE_RESUME_PATH,
    ENGINE_ORCHESTRATE_STREAM_PATH,
    ENGINE_RESEARCH_PATH,
    ENGINE_STREAM_PATH,
    EngineStreamTransportResponse,
    EngineTransportResponse,
)
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS as PC_MEMBER_LIMITS
from padiem_ai_core.tier_limits import ADMIN_LIMITS as ADMIN_MODEL_LIMITS
from .model_request_tier import current_model_limits
from .swallowed_failure_log import log_swallowed_failure
from padiem_ai_engine_client.orchestration_stream import MAX_NDJSON_TERMINAL_LINE_BYTES

_LOG = logging.getLogger(__name__)

# Same envelope as ``worker_orchestration``: a Host/Worker parity test pins these
# values, so a later widening of one side cannot silently skip the other.
MAX_ENGINE_REQUEST_BYTES = 256 * 1024
MAX_ENGINE_MODEL_REQUEST_BYTES = 6_000_000
MAX_ENGINE_RESPONSE_BYTES = 10 * 1024 * 1024
MODEL_REQUEST_PATHS = frozenset(
    {
        ENGINE_ORCHESTRATE_PATH,
        ENGINE_ORCHESTRATE_RESUME_PATH,
        ENGINE_ORCHESTRATE_STREAM_PATH,
    }
)
# #9098: a verified administrator's model-bound Engine work is not cut by our request
# timeout. The research evidence lane and the attachment upload are that work too; health
# and cancel answer in one reply and keep the member window.
ADMIN_UNBOUNDED_PATHS = MODEL_REQUEST_PATHS | frozenset({ENGINE_RESEARCH_PATH, ENGINE_MULTIMODAL_ATTACHMENTS_PATH})
_MAX_ATTACHMENT_BASE64_CHARS = ((MAX_B14_IMAGE_BYTES + 2) // 3) * 4 + 4
MAX_ATTACHMENT_REQUEST_BYTES = _MAX_ATTACHMENT_BASE64_CHARS + (8 * 1024)
ALLOWED_PATHS = frozenset(
    {
        ENGINE_HEALTH_PATH,
        ENGINE_RESEARCH_PATH,
        ENGINE_ORCHESTRATE_PATH,
        ENGINE_ORCHESTRATE_RESUME_PATH,
        ENGINE_ORCHESTRATE_CANCEL_PATH,
        ENGINE_MULTIMODAL_ATTACHMENTS_PATH,
        ENGINE_DOCUMENT_ADMISSION_PATH,
    }
)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_TIMEOUT_SECONDS = PC_MEMBER_LIMITS.chat_engine_seconds
# The Worker path has no client-side read cap; its bound is the deployment's
# model idle budget. The host uses the same number the Engine itself applies.
DEFAULT_STREAM_TIMEOUT_SECONDS = PC_MEMBER_LIMITS.chat_engine_stream_seconds
# A non-200 Engine answer is one bounded JSON error, never a stream.
MAX_STREAM_ERROR_BODY_BYTES = 64 * 1024
STREAM_CHUNK_BYTES = 65_536
STREAM_PATHS = frozenset({ENGINE_ORCHESTRATE_STREAM_PATH, ENGINE_STREAM_PATH})


class LocalEngineTransportError(ValueError):
    """A host Engine target or response that the transport refuses to carry."""

    def __init__(self, message: str, *, timed_out: bool = False) -> None:
        super().__init__(message)
        self.timed_out = timed_out


def local_engine_origin(value: object) -> str:
    """Return the normalized loopback origin, or refuse it.

    Only a bare ``http://<loopback>:<port>`` is accepted: the Engine is
    co-located with the Chat host, so a routable origin would mean a different
    trust boundary and no TLS/credential decision has been made for it.
    """

    raw = value.strip() if isinstance(value, str) else ""
    parsed = urlparse(raw)
    try:
        port = parsed.port
    except ValueError:
        raise LocalEngineTransportError("local engine origin had an invalid port") from None
    if (
        not raw
        or parsed.scheme != "http"
        or parsed.hostname not in LOOPBACK_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or not port
    ):
        raise LocalEngineTransportError(
            "local engine origin must be a bare loopback http origin"
        )
    return f"http://{parsed.netloc}"


class LocalEngineHttpTransport:
    """``EngineTransport`` over one loopback HTTP origin.

    ``client`` is injectable so a test can supply a MockTransport; otherwise one
    short-lived client per request is used, because a cron tick runs inside its
    own event loop and a cached client would be bound to a dead one.
    """

    def __init__(
        self,
        origin: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = MAX_ENGINE_RESPONSE_BYTES,
        stream_timeout: float = DEFAULT_STREAM_TIMEOUT_SECONDS,
    ) -> None:
        self._origin = local_engine_origin(origin)
        self._client = client
        # #6615: completed (non-stream) Engine calls reuse one client per event
        # loop. A cron tick builds its own loop, so the client is keyed by loop
        # rather than cached globally — the reason this module used to open one
        # per request no longer applies to the completed lane.
        self._clients: dict[int, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}
        self._timeout = timeout
        self._max_response_bytes = max_response_bytes
        self._stream_timeout = stream_timeout
        if client is not None and getattr(client, "follow_redirects", False):
            raise LocalEngineTransportError(
                "local engine client must not follow redirects"
            )

    @property
    def origin(self) -> str:
        return self._origin

    async def request(
        self,
        *,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
    ) -> EngineTransportResponse:
        path, normalized_method, forwarded = self._validated(
            method=method, url=url, headers=headers, body=body
        )
        target = self._origin + path
        request_timeout = self._request_timeout(path, body)
        unbounded = request_timeout is None
        if self._client is not None:
            return await self._send(
                self._client,
                normalized_method,
                target,
                forwarded,
                body,
                timeout=request_timeout if not unbounded and request_timeout > self._timeout else None,
                unbounded=unbounded,
            )
        return await self._send(
            self._loop_client(),
            normalized_method,
            target,
            forwarded,
            body,
            timeout=request_timeout,
            unbounded=unbounded,
        )

    def _request_timeout(self, path: str, body: bytes | None) -> float | None:
        """#7459: PC tool turns carry timeout_seconds=None (#5573) and may exceed 30s."""
        if path in ADMIN_UNBOUNDED_PATHS and current_model_limits.get() is ADMIN_MODEL_LIMITS:
            return None
        if path not in (ENGINE_ORCHESTRATE_PATH, ENGINE_ORCHESTRATE_RESUME_PATH) or not body:
            return self._timeout
        try:
            parsed = json.loads(body)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="local_engine_transport",
                stage="request_timeout_body_parse", exc=exc)
            return self._timeout
        if not isinstance(parsed, Mapping):
            return self._timeout
        gateway = parsed.get("pc_gateway")
        if isinstance(gateway, Mapping) and gateway.get("unbounded_wait") is True:
            from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS
            return ADMIN_LIMITS.chat_engine_seconds
        exec_ctx = parsed.get("execution_context")
        if isinstance(exec_ctx, Mapping):
            if (
                "timeout_seconds" in exec_ctx
                and exec_ctx.get("timeout_seconds") is None
                and ("agent_plan" in parsed or "pc_tools" in parsed)
            ):
                return self._stream_timeout
            raw_timeout = exec_ctx.get("timeout_seconds")
            if (
                isinstance(raw_timeout, (int, float))
                and not isinstance(raw_timeout, bool)
                and raw_timeout > self._timeout
            ):
                return min(float(raw_timeout) + 5.0, self._stream_timeout)
        return self._timeout

    def _loop_client(self) -> httpx.AsyncClient:
        """The completed-lane client for the running loop, created on first use."""
        loop = asyncio.get_running_loop()
        loop_key = id(loop)
        # id(loop) is reused once a finished loop is collected: drop clients of
        # closed loops and check the owner, so a later loop never gets a client
        # bound to a dead loop (and entries do not pile up per cron tick).
        for key in [k for k, (owner, _) in self._clients.items() if owner.is_closed()]:
            del self._clients[key]
        entry = self._clients.get(loop_key)
        client = entry[1] if entry is not None and entry[0] is loop else None
        if client is None:
            client = httpx.AsyncClient(follow_redirects=False, timeout=self._timeout)
            self._clients[loop_key] = (loop, client)
        return client

    async def aclose(self) -> None:
        """Close every pooled completed-lane client (host shutdown)."""
        clients, self._clients = self._clients, {}
        for _owner, client in clients.values():
            await client.aclose()

    async def stream_request(
        self,
        *,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
    ) -> EngineStreamTransportResponse:
        """Carry the Engine's NDJSON stream one chunk at a time (#3930 parity).

        Same target rules as the Worker transport: POST on the one stream path,
        bounded request body, no redirects. Unlike the completed lane this never
        buffers the answer: each chunk is handed on as it arrives, and closing
        the iterator tears the Engine connection down so the Engine's own
        disconnect watcher stops the Core run.
        """

        path, normalized_method, forwarded = self._validated(
            method=method,
            url=url,
            headers=headers,
            body=body,
            extra_paths=STREAM_PATHS,
        )
        if normalized_method != "POST" or path not in STREAM_PATHS:
            raise LocalEngineTransportError(
                "Engine stream target or request is unsupported"
            )
        target = self._origin + path
        # The same server-verified gateway grade governs streaming as the
        # completed lane; None disables our idle/request timeout only.
        admin_wait = self._request_timeout(ENGINE_ORCHESTRATE_PATH, body) is None
        client = self._client
        started = perf_counter()
        owns_client = client is None
        if client is None:
            client = httpx.AsyncClient(
                follow_redirects=False, timeout=None if admin_wait else self._stream_timeout
            )
        try:
            request = client.build_request(
                normalized_method, target, headers=forwarded, content=body,
                **({"timeout": None} if admin_wait else {}),
            )
            response = await client.send(request, stream=True)
        except httpx.HTTPError:
            record_duration('p01', (perf_counter() - started) * 1000)
            if owns_client:
                await client.aclose()
            raise LocalEngineTransportError(
                "local engine stream request failed"
            ) from None
        content_type = str(response.headers.get("content-type", ""))
        status = int(response.status_code)

        if status != 200:
            # The Engine answers an error as JSON, not as events. Read it bounded
            # so the client can report the status instead of parsing garbage.
            buffered = bytearray()
            try:
                async for chunk in response.aiter_bytes():
                    buffered.extend(chunk)
                    if len(buffered) > MAX_STREAM_ERROR_BODY_BYTES:
                        break
            except httpx.HTTPError:
                pass
            finally:
                await response.aclose()
                if owns_client:
                    await client.aclose()
                record_duration('p01', (perf_counter() - started) * 1000)
            return EngineStreamTransportResponse(
                status=status,
                chunks=_once(bytes(buffered)),
                headers={"content-type": content_type or "application/json"},
            )

        async def iter_chunks():
            try:
                async for chunk in response.aiter_bytes():
                    if len(chunk) > MAX_NDJSON_TERMINAL_LINE_BYTES:
                        raise LocalEngineTransportError(
                            "Engine stream chunk exceeded the safety bound"
                        )
                    for start in range(0, len(chunk), STREAM_CHUNK_BYTES):
                        yield chunk[start:start + STREAM_CHUNK_BYTES]
            except httpx.HTTPError:
                raise LocalEngineTransportError(
                    "local engine stream was interrupted"
                ) from None
            finally:
                await response.aclose()
                if owns_client:
                    await client.aclose()
                record_duration('p01', (perf_counter() - started) * 1000)

        return EngineStreamTransportResponse(
            status=status,
            chunks=iter_chunks(),
            headers={"content-type": content_type or "application/x-ndjson"},
        )

    async def open_request(
        self, *, method: str, url: str, headers: Mapping[str, str], body: bytes | None,
    ) -> EngineTransportResponse | EngineStreamTransportResponse:
        """``request`` for a caller that accepts NDJSON too: same target, waits and failures.

        An NDJSON answer is handed on while it arrives; any other answer is read whole, as ever.
        """
        path, normalized_method, forwarded = self._validated(
            method=method, url=url, headers=headers, body=body)
        client = self._client or self._loop_client()
        started = perf_counter()
        try:
            response = await client.send(client.build_request(
                normalized_method, self._origin + path, headers=forwarded, content=body,
                timeout=self._request_timeout(path, body)), stream=True)
        except httpx.HTTPError as exc:
            raise _request_failed(exc, started) from None
        chunks = self._received(response, started)
        content_type = str(response.headers.get("content-type", ""))
        status = int(response.status_code)
        if status == 200 and content_type.startswith("application/x-ndjson"):
            return EngineStreamTransportResponse(
                status=status, chunks=chunks, headers={"content-type": content_type})
        received = bytearray()
        async for chunk in chunks:
            received.extend(chunk)
            if len(received) > self._max_response_bytes:
                await chunks.aclose()
                raise LocalEngineTransportError("Engine response exceeded the host transport safety limit")
        return EngineTransportResponse(
            status=status, body=bytes(received),
            headers={"content-type": content_type} if content_type else {})

    @staticmethod
    async def _received(response: httpx.Response, started: float):
        """The body as it arrives; closing it closes the Engine's own request."""
        try:
            async for chunk in response.aiter_bytes():
                yield chunk
            record_duration("p01", (perf_counter() - started) * 1000)
        except httpx.HTTPError as exc:
            raise _request_failed(exc, started) from None
        finally:
            await response.aclose()

    def _validated(
        self,
        *,
        method: object,
        url: object,
        headers: Mapping[str, str],
        body: bytes | None,
        extra_paths: frozenset[str] = frozenset(),
    ) -> tuple[str, str, dict[str, str]]:
        normalized_method = method.upper() if isinstance(method, str) else ""
        parsed = urlparse(url) if isinstance(url, str) else None
        expected_netloc = urlparse(ENGINE_INTERNAL_ORIGIN).netloc
        if (
            parsed is None
            or parsed.scheme != "https"
            or parsed.netloc != expected_netloc
            or parsed.query
            or parsed.fragment
            or parsed.path not in (ALLOWED_PATHS | extra_paths)
            or normalized_method not in {"GET", "POST"}
            or (parsed.path == ENGINE_HEALTH_PATH and normalized_method != "GET")
            or (parsed.path != ENGINE_HEALTH_PATH and normalized_method != "POST")
        ):
            raise LocalEngineTransportError(
                "Engine client requested an unsupported internal target"
            )
        if body is not None:
            if not isinstance(body, bytes):
                raise LocalEngineTransportError("Engine request body must be bytes")
            if len(body) > self._body_limit(parsed.path):
                raise LocalEngineTransportError(
                    "Engine request exceeded the host transport safety limit"
                )
        forwarded = {str(name): str(value) for name, value in dict(headers).items()}
        if body is not None and not any(
            name.lower() == "content-type" for name in forwarded
        ):
            forwarded["content-type"] = "application/json"
        return parsed.path, normalized_method, forwarded

    def _body_limit(self, path: str) -> int:
        if path == ENGINE_MULTIMODAL_ATTACHMENTS_PATH:
            return MAX_ATTACHMENT_REQUEST_BYTES
        if path in MODEL_REQUEST_PATHS:
            return MAX_ENGINE_MODEL_REQUEST_BYTES
        return MAX_ENGINE_REQUEST_BYTES

    async def _send(
        self,
        client: httpx.AsyncClient,
        method: str,
        target: str,
        headers: Mapping[str, str],
        body: bytes | None,
        *,
        timeout: float | None = None,
        unbounded: bool = False,
    ) -> EngineTransportResponse:
        started = perf_counter()
        received = bytearray()
        stream_kwargs = ({"timeout": None} if unbounded else
                         {"timeout": timeout} if timeout is not None else {})
        try:
            async with client.stream(
                method, target, headers=headers, content=body, **stream_kwargs
            ) as response:
                async for chunk in response.aiter_bytes():
                    received.extend(chunk)
                    if len(received) > self._max_response_bytes:
                        raise LocalEngineTransportError(
                            "Engine response exceeded the host transport safety limit"
                        )
                content_type = response.headers.get("content-type")
                response_headers = (
                    {"content-type": str(content_type)} if content_type else {}
                )
                record_duration("p01", (perf_counter() - started) * 1000)
                return EngineTransportResponse(
                    status=int(response.status_code),
                    body=bytes(received),
                    headers=response_headers,
                )
        except httpx.HTTPError as exc:
            raise _request_failed(exc, started) from None


def _request_failed(exc: httpx.HTTPError, started: float) -> LocalEngineTransportError:
    # Connection, timeout and protocol failures carry a URL and a type
    # that must not travel into a public status line.
    record_duration("p01", (perf_counter() - started) * 1000)
    if isinstance(exc, httpx.TimeoutException):
        return LocalEngineTransportError("local engine request timed out", timed_out=True)
    return LocalEngineTransportError("local engine request failed")


__all__ = [
    "ALLOWED_PATHS",
    "DEFAULT_STREAM_TIMEOUT_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "LOOPBACK_HOSTS",
    "LocalEngineHttpTransport",
    "LocalEngineTransportError",
    "MAX_ATTACHMENT_REQUEST_BYTES",
    "MAX_ENGINE_MODEL_REQUEST_BYTES",
    "MAX_ENGINE_REQUEST_BYTES",
    "MAX_ENGINE_RESPONSE_BYTES",
    "MAX_STREAM_ERROR_BODY_BYTES",
    "MODEL_REQUEST_PATHS",
    "STREAM_PATHS",
    "local_engine_origin",
]


async def _once(payload: bytes):
    """A single-frame iterator for a non-200 Engine answer."""

    if payload:
        yield payload
