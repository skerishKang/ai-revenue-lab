from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
import json
from typing import Any, Mapping

import httpx

from .b14_execution import (
    B14ChatRequest,
    B14ExecutionConfig,
    B14ExecutionError,
    B14RouteMetadata,
    _parse_route_metadata,
    _parse_usage,
    _safe_string,
)
from .contracts import UsageMetadata
from .tool_channel import (
    MAX_TOOL_ARGUMENT_CHARS,
    MAX_TOOL_SIGNATURE_CHARS,
    ToolCall,
)

B14_STREAM_PREVIEW_PATH = "/api/pilot/v1/chat/completions/stream-preview"


def _tool_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _tool_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_tool_json_value(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class B14StreamToolCall(ToolCall):
    """One complete call; consumers must await successful stream completion."""

    index: int = 0

    def __post_init__(self) -> None:
        ToolCall.__post_init__(self)
        if isinstance(self.index, bool) or not isinstance(self.index, int) or self.index < 0:
            raise ValueError("tool call index must be a non-negative integer")

    def to_public_dict(self) -> dict[str, Any]:
        payload = {
            "id": self.id,
            "name": self.name,
            "arguments": _tool_json_value(self.arguments),
            "index": self.index,
        }
        if self.signature is not None:
            payload["signature"] = self.signature
        return payload


@dataclass(frozen=True, slots=True)
class B14StreamEvent:
    response_id: str | None = None
    model: str | None = None
    delta_content: str | None = None
    # A thinking-summary fragment rides its own delta field so it never shares
    # a byte with the answer body. Consumers may show it as it arrives; it is
    # never part of the answer and never stored.
    delta_thought: str | None = None
    finish_reason: str | None = None
    usage: UsageMetadata = field(default_factory=UsageMetadata)
    route: B14RouteMetadata = field(default_factory=B14RouteMetadata)
    done: bool = False
    tool_call: B14StreamToolCall | None = None
    # #4727: the provider's opaque continuation token for this event's own text.
    # A call carries its token on the call; signed answer text carries it here.
    # Consumers relay it unchanged and return it with the text it belongs to.
    signature: str | None = None

    def __post_init__(self) -> None:
        for name in ("response_id", "model", "delta_content", "delta_thought", "finish_reason"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{name} must be a string or None")
        if self.signature is not None:
            if (
                not isinstance(self.signature, str)
                or not self.signature.strip()
                or len(self.signature) > MAX_TOOL_SIGNATURE_CHARS
            ):
                raise ValueError("signature must be a bounded string")
        if not isinstance(self.usage, UsageMetadata):
            raise ValueError("usage must be UsageMetadata")
        if not isinstance(self.route, B14RouteMetadata):
            raise ValueError("route must be B14RouteMetadata")
        if not isinstance(self.done, bool):
            raise ValueError("done must be a boolean")
        if self.tool_call is not None:
            if not isinstance(self.tool_call, B14StreamToolCall):
                raise ValueError("tool_call must be B14StreamToolCall or None")
            if self.delta_content is not None or self.done:
                raise ValueError("tool call event must not contain delta or completion")
        if self.done and (
            self.delta_content is not None
            or self.delta_thought is not None
            or self.signature is not None
            or any(
                value is not None
                for value in (
                    self.usage.input_tokens,
                    self.usage.output_tokens,
                    self.usage.total_tokens,
                )
            )
        ):
            raise ValueError("done event must not contain delta or usage")

    def to_public_dict(self) -> dict[str, Any]:
        payload = {
            "response_id": self.response_id,
            "model": self.model,
            "delta_content": self.delta_content,
            "finish_reason": self.finish_reason,
            "usage": self.usage.to_public_dict(),
            "route": self.route.to_public_dict(),
            "done": self.done,
        }
        if self.delta_thought is not None:
            payload["delta_thought"] = self.delta_thought
        if self.signature is not None:
            payload["signature"] = self.signature
        if self.tool_call is not None:
            payload["tool_call"] = self.tool_call.to_public_dict()
        return payload


@dataclass(frozen=True, slots=True)
class _SSEFrame:
    event: str
    data: str


def _pop_sse_frames(buffer: bytes) -> tuple[list[bytes], bytes]:
    frames: list[bytes] = []
    rest = buffer
    while True:
        candidates: list[tuple[int, bytes]] = []
        for separator in (b"\r\n\r\n", b"\n\n"):
            index = rest.find(separator)
            if index >= 0:
                candidates.append((index, separator))
        if not candidates:
            return frames, rest
        index, separator = min(candidates, key=lambda item: item[0])
        frames.append(rest[:index])
        rest = rest[index + len(separator) :]


def _decode_sse_frame(raw: bytes) -> _SSEFrame | None:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise B14ExecutionError(
            "malformed_upstream",
            "Business 14 returned malformed streaming data.",
            upstream_status_code=200,
        ) from exc

    event_name = "message"
    data_lines: list[str] = []
    for line in text.splitlines():
        if not line or line.startswith(":"):
            continue
        if line.startswith("event:"):
            value = line[6:]
            if value.startswith(" "):
                value = value[1:]
            event_name = value.strip() or "message"
            continue
        if line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            data_lines.append(value)
            continue
        # id/retry and unknown SSE extension fields are deliberately ignored.

    if not data_lines:
        return None
    return _SSEFrame(event=event_name, data="\n".join(data_lines).strip())


def _malformed(message: str = "Business 14 returned malformed streaming data.") -> B14ExecutionError:
    return B14ExecutionError(
        "malformed_upstream",
        message,
        upstream_status_code=200,
    )


def _parse_error_frame(frame: _SSEFrame) -> B14ExecutionError:
    try:
        payload = json.loads(frame.data)
    except (json.JSONDecodeError, ValueError) as exc:
        raise _malformed() from exc
    if not isinstance(payload, Mapping):
        raise _malformed()
    raw_error = payload.get("error")
    if not isinstance(raw_error, Mapping):
        raise _malformed()
    code = _safe_string(raw_error.get("code"), limit=120)
    message = _safe_string(raw_error.get("message"), limit=500)
    if code is None or message is None:
        raise _malformed()
    return B14ExecutionError(
        code,
        message,
        upstream_status_code=200,
        retryable=False,
    )


def _parse_tool_frame(frame: _SSEFrame) -> B14StreamEvent:
    try:
        payload = json.loads(frame.data)
        if not isinstance(payload, dict):
            raise ValueError("expected event object")
        if frame.event == "done":
            reason = payload.get("finish_reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("expected finish reason")
            return B14StreamEvent(done=True, finish_reason=reason)
        raw_arguments = payload.get("arguments")
        if not isinstance(raw_arguments, str) or len(raw_arguments) > MAX_TOOL_ARGUMENT_CHARS:
            raise ValueError("expected bounded JSON arguments")
        arguments = json.loads(raw_arguments)
        if not isinstance(arguments, dict):
            raise ValueError("expected argument object")
        # Python's JSON decoder accepts NaN/Infinity, which are not JSON values.
        json.dumps(arguments, allow_nan=False)
        return B14StreamEvent(
            tool_call=B14StreamToolCall(
                id=payload.get("id"),
                name=payload.get("name"),
                arguments=arguments,
                index=payload.get("index"),
                signature=payload.get("signature"),
            )
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise _malformed() from exc


def _parse_data_frame(frame: _SSEFrame, *, tools_requested: bool = False) -> B14StreamEvent:
    if tools_requested and frame.event in {"tool_call", "done"}:
        return _parse_tool_frame(frame)
    if frame.event != "message":
        if frame.event == "error":
            raise _parse_error_frame(frame)
        raise _malformed("Business 14 returned an unsupported streaming event.")

    if frame.data == "[DONE]":
        return B14StreamEvent(done=True)
    if not frame.data:
        raise _malformed()

    try:
        payload = json.loads(frame.data)
    except (json.JSONDecodeError, ValueError) as exc:
        raise _malformed() from exc
    if not isinstance(payload, Mapping):
        raise _malformed()
    if payload.get("object") != "chat.completion.chunk":
        raise _malformed("Business 14 returned an unexpected streaming response shape.")

    response_id = _safe_string(payload.get("id"), limit=300)
    model = _safe_string(payload.get("model"), limit=300)
    if payload.get("id") is not None and response_id is None:
        raise _malformed()
    if payload.get("model") is not None and model is None:
        raise _malformed()

    raw_route = payload.get("business14")
    if not isinstance(raw_route, Mapping):
        raise _malformed("Business 14 streaming chunk did not contain route metadata.")
    route = _parse_route_metadata(payload)

    choices = payload.get("choices")
    if not isinstance(choices, list):
        raise _malformed()

    usage = _parse_usage(payload)
    delta_content: str | None = None
    delta_thought: str | None = None
    finish_reason: str | None = None
    # #4727: an opaque provider token beside the text, relayed unchanged. A
    # provider that never issues one keeps producing the exact frame it did
    # before and this stays None.
    signature = payload.get("signature")
    if signature is not None and (
        not isinstance(signature, str)
        or not signature.strip()
        or len(signature) > MAX_TOOL_SIGNATURE_CHARS
    ):
        raise _malformed("Business 14 returned an invalid stream signature.")
    if choices:
        choice = choices[0]
        if not isinstance(choice, Mapping):
            raise _malformed()
        delta = choice.get("delta")
        if not isinstance(delta, Mapping):
            raise _malformed()
        content = delta.get("content")
        if content is not None and not isinstance(content, str):
            raise _malformed()
        delta_content = content
        # A thinking-summary fragment is either a string or absent. Any other
        # value is a wire change this parser must not silently swallow.
        thought = delta.get("reasoning_content")
        if thought is not None and not isinstance(thought, str):
            raise _malformed("Business 14 returned a non-string thought delta.")
        delta_thought = thought
        finish_reason_raw = choice.get("finish_reason")
        if finish_reason_raw is not None and not isinstance(finish_reason_raw, str):
            raise _malformed()
        finish_reason = finish_reason_raw
    elif all(
        value is None
        for value in (
            usage.input_tokens,
            usage.output_tokens,
            usage.total_tokens,
        )
    ):
        raise _malformed()

    return B14StreamEvent(
        response_id=response_id,
        model=model,
        delta_content=delta_content,
        delta_thought=delta_thought,
        finish_reason=finish_reason,
        usage=usage,
        route=route,
        signature=signature,
    )


def _validate_stream_request(request: B14ChatRequest) -> None:
    if not isinstance(request, B14ChatRequest):
        raise ValueError("request must be B14ChatRequest")
    # No automatic route exists; an id outside the registered catalog is
    # refused by B14's ordinary unknown-model handling. #4317: there is no
    # attempt budget to constrain. The streaming lane tries the candidates the
    # declared product grade allows, in order, and the gateway owns that list.


def _raise_status_error(status_code: int) -> None:
    if status_code in {401, 403}:
        raise B14ExecutionError(
            "upstream_auth_error",
            "Business 14 rejected the service request authorization.",
            upstream_status_code=status_code,
        )
    if status_code == 429:
        raise B14ExecutionError(
            "upstream_rate_limited",
            "Business 14 is rate limiting requests.",
            upstream_status_code=status_code,
            retryable=True,
        )
    if 400 <= status_code < 500:
        raise B14ExecutionError(
            "upstream_request_error",
            "Business 14 rejected the request.",
            upstream_status_code=status_code,
        )
    if status_code >= 500:
        raise B14ExecutionError(
            "upstream_server_error",
            "Business 14 returned a server error.",
            upstream_status_code=status_code,
            retryable=True,
        )
    if status_code < 200 or status_code >= 300:
        raise B14ExecutionError(
            "upstream_request_error",
            "Business 14 returned an unsupported HTTP status.",
            upstream_status_code=status_code,
        )


class B14StreamingClient:
    def __init__(
        self,
        config: B14ExecutionConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not isinstance(config, B14ExecutionConfig):
            raise ValueError("config must be B14ExecutionConfig")
        self._config = config
        self._transport = transport

    @property
    def config(self) -> B14ExecutionConfig:
        return self._config

    @property
    def stream_preview_url(self) -> str:
        return self._config.base_url + B14_STREAM_PREVIEW_PATH

    async def stream(self, request: B14ChatRequest) -> AsyncIterator[B14StreamEvent]:
        """Stream one explicit manual route through the existing staged preview."""
        _validate_stream_request(request)
        iterator = self._stream_request(request, self.stream_preview_url)
        try:
            async for event in iterator:
                yield event
        finally:
            await iterator.aclose()

    async def _stream_request(
        self,
        request: B14ChatRequest,
        url: str,
    ) -> AsyncIterator[B14StreamEvent]:
        payload = request.to_payload()
        payload["stream"] = True
        timeout = httpx.Timeout(
            connect=self._config.timeout_seconds,
            read=self._config.timeout_seconds,
            write=min(self._config.timeout_seconds, 20.0),
            pool=min(self._config.timeout_seconds, 10.0),
        )

        # Bound each SSE frame, not the cumulative healthy provider output.
        buffer = b""
        saw_done = False
        last_route = B14RouteMetadata()
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=timeout,
                follow_redirects=False,
            ) as client:
                # Workers Service Bindings and JS Fetch may ignore HTTPX's
                # per-read timeout. Guard *header arrival only*, not the
                # entire healthy SSE lifetime, and release the stream on stop.
                async with AsyncExitStack() as stack:
                    async with asyncio.timeout(self._config.timeout_seconds):
                        response = await stack.enter_async_context(
                            client.stream(
                                "POST",
                                url,
                                json=payload,
                                headers=self._config.attribution_headers() or None,
                            )
                        )
                    status_code = response.status_code
                    if status_code == 422 and response.headers.get("x-b14-request-error") == "input_too_long":
                        raise B14ExecutionError("input_too_long", "Conversation input is too long.",
                                                upstream_status_code=status_code)
                    _raise_status_error(status_code)
                    content_type = response.headers.get("content-type", "").lower()
                    if not content_type.startswith("text/event-stream"):
                        raise B14ExecutionError(
                            "malformed_upstream",
                            "Business 14 streaming endpoint returned an unexpected content type.",
                            upstream_status_code=status_code,
                        )

                    # ZCode parity: refresh the idle watchdog for every
                    # incoming chunk, even on transports without native
                    # HTTPX read-idle enforcement. Never add a total SSE cap.
                    incoming = response.aiter_bytes()
                    while True:
                        try:
                            async with asyncio.timeout(self._config.timeout_seconds):
                                chunk = await anext(incoming)
                        except StopAsyncIteration:
                            break
                        # A transport chunk can contain many short, valid
                        # frames. Slice it so parser memory remains bounded.
                        frame_cap = self._config.max_response_bytes
                        for start in range(0, len(chunk), frame_cap):
                            frames, buffer = _pop_sse_frames(
                                buffer + chunk[start:start + frame_cap]
                            )
                            if len(buffer) > frame_cap or any(
                                len(frame) + 2 > frame_cap for frame in frames
                            ):
                                raise B14ExecutionError(
                                    "upstream_response_too_large",
                                    "Business 14 stream frame exceeds parser safety limit.",
                                    upstream_status_code=status_code,
                                )
                            for raw_frame in frames:
                                decoded = _decode_sse_frame(raw_frame)
                                if decoded is None:
                                    continue
                                event = _parse_data_frame(
                                    decoded, tools_requested=bool(request.tools)
                                )
                                if event.done:
                                    saw_done = True
                                    yield B14StreamEvent(
                                        route=last_route, done=True, finish_reason=event.finish_reason
                                    )
                                    return
                                if event.tool_call is None:
                                    last_route = event.route
                                yield event

                    if buffer.strip():
                        decoded = _decode_sse_frame(buffer)
                        if decoded is not None:
                            event = _parse_data_frame(
                                decoded, tools_requested=bool(request.tools)
                            )
                            if event.done:
                                saw_done = True
                                yield B14StreamEvent(
                                    route=last_route, done=True, finish_reason=event.finish_reason
                                )
                                return
                            if event.tool_call is None:
                                last_route = event.route
                            yield event
        except B14ExecutionError:
            raise
        except TimeoutError as exc:
            raise B14ExecutionError(
                "upstream_timeout",
                "Business 14 model stream was idle beyond the configured timeout.",
                retryable=True,
            ) from exc
        except httpx.TimeoutException as exc:
            raise B14ExecutionError(
                "upstream_timeout",
                "Business 14 did not respond before the configured timeout.",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise B14ExecutionError(
                "upstream_unavailable",
                "Business 14 transport is unavailable.",
                retryable=True,
            ) from exc

        if not saw_done:
            raise B14ExecutionError(
                "malformed_upstream",
                "Business 14 streaming response ended without a completion marker.",
                upstream_status_code=200,
            )