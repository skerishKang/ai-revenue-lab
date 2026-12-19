from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import datetime
from dataclasses import dataclass
import time
from typing import Any, Protocol
import uuid

from .thought_filter import ThoughtFilter

from .b14_execution import (
    B14ChatRequest,
    B14ExecutionError,
    B14RouteMetadata,
)
from .b14_streaming import B14StreamEvent, B14StreamToolCall
from .contracts import ErrorClass, RunMetadata, RunStatus, UsageMetadata
from .execution_runtime import (
    ExecutionRequest,
    ExecutionRuntimeError,
    _compose_system_instruction,
    _error_class_for_b14,
    _native_model_parameters,
    _normalize_model_policy,
    _safe_identifier,
    _safe_message_for_b14,
    _selected_model,
    _selected_provider,
)


class B14StreamExecutor(Protocol):
    def stream(self, request: B14ChatRequest) -> AsyncIterator[B14StreamEvent]: ...


def _has_usage(usage: UsageMetadata) -> bool:
    return any(
        value is not None
        for value in (usage.input_tokens, usage.output_tokens, usage.total_tokens)
    )


def _observed_model(route: B14RouteMetadata, chunk_model: str | None) -> str | None:
    return _selected_model(route) or chunk_model


@dataclass(frozen=True, slots=True)
class StreamingExecutionEvent:
    """Text or a complete tool call; tool consumers must await successful done."""

    delta_content: str | None
    answer: str | None
    finish_reason: str | None
    route: B14RouteMetadata
    metadata: RunMetadata
    done: bool = False
    tool_call: B14StreamToolCall | None = None
    # A thinking-summary fragment for this turn. It is presentation-only: the
    # runtime never appends it to `answer`, and a consumer that does not render
    # it simply drops the field.
    delta_thought: str | None = None
    # Set on the terminal event when the visible answer was cut by an unclosed
    # thought block, so stream consumers can apply the same retry guidance as
    # the completed response.
    answer_truncated: bool = False

    def __post_init__(self) -> None:
        if self.delta_content is not None and not isinstance(self.delta_content, str):
            raise ValueError("delta_content must be a string or None")
        if self.delta_thought is not None and not isinstance(self.delta_thought, str):
            raise ValueError("delta_thought must be a string or None")
        if not isinstance(self.answer_truncated, bool):
            raise ValueError("answer_truncated must be a boolean")
        if self.answer is not None and not isinstance(self.answer, str):
            raise ValueError("answer must be a string or None")
        if self.finish_reason is not None and not isinstance(self.finish_reason, str):
            raise ValueError("finish_reason must be a string or None")
        if not isinstance(self.route, B14RouteMetadata):
            raise ValueError("route must be B14RouteMetadata")
        if not isinstance(self.metadata, RunMetadata):
            raise ValueError("metadata must be RunMetadata")
        if not isinstance(self.done, bool):
            raise ValueError("done must be a boolean")

        if self.tool_call is not None:
            if not isinstance(self.tool_call, B14StreamToolCall):
                raise ValueError("tool_call must be B14StreamToolCall or None")
            if self.delta_content is not None or self.done:
                raise ValueError("tool call event must not contain delta or completion")

        if self.done:
            if self.delta_content is not None or self.delta_thought is not None:
                raise ValueError("terminal event must not contain delta_content or delta_thought")
            if self.answer is None or (
                not self.answer.strip() and self.finish_reason != "tool_calls"
            ):
                raise ValueError("terminal event must contain a non-empty answer")
            if self.metadata.status is not RunStatus.COMPLETED:
                raise ValueError("terminal event metadata must be completed")
        else:
            if self.answer is not None:
                raise ValueError("progress event must not contain final answer")
            if not self.delta_content and self.delta_thought is None and self.tool_call is None:
                raise ValueError("progress event must contain a non-empty delta, thought or tool call")
            if self.metadata.status is not RunStatus.MODEL_RUNNING:
                raise ValueError("progress event metadata must be model_running")

    def to_public_dict(self) -> dict[str, Any]:
        payload = {
            "delta_content": self.delta_content,
            "answer": self.answer,
            "finish_reason": self.finish_reason,
            "route": self.route.to_public_dict(),
            "metadata": self.metadata.to_public_dict(),
            "done": self.done,
        }
        if self.delta_thought is not None:
            payload["delta_thought"] = self.delta_thought
        if self.tool_call is not None:
            payload["tool_call"] = self.tool_call.to_public_dict()
        if self.answer_truncated:
            payload["answer_truncated"] = True
        return payload


class StreamingExecutionRuntime:
    def __init__(
        self,
        *,
        app_id: str,
        b14_stream_client: B14StreamExecutor,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._app_id = _safe_identifier("app_id", app_id)
        if not callable(getattr(b14_stream_client, "stream", None)):
            raise ValueError("b14_stream_client must expose stream(request)")
        if not callable(clock):
            raise ValueError("clock must be callable")
        if wall_clock is not None and not callable(wall_clock):
            raise ValueError("wall_clock must be callable")
        self._b14_stream_client = b14_stream_client
        self._clock = clock
        self._wall_clock = wall_clock

    @property
    def app_id(self) -> str:
        return self._app_id

    def _duration_ms(self, started_at: float) -> int:
        elapsed = self._clock() - started_at
        return max(0, int(round(elapsed * 1000)))

    def _metadata(
        self,
        *,
        request: ExecutionRequest,
        trace_id: str,
        status: RunStatus,
        started_at: float,
        route: B14RouteMetadata | None = None,
        usage: UsageMetadata | None = None,
        chunk_model: str | None = None,
        error_class: ErrorClass | None = None,
    ) -> RunMetadata:
        observed_route = route or B14RouteMetadata()
        return RunMetadata(
            trace_id=trace_id,
            app_id=self._app_id,
            agent_id=request.agent.id,
            session_id=request.session_id,
            status=status,
            provider=_selected_provider(observed_route),
            model=_observed_model(observed_route, chunk_model),
            duration_ms=self._duration_ms(started_at),
            usage=usage or UsageMetadata(),
            error_class=error_class,
        )

    def _runtime_error(
        self,
        *,
        request: ExecutionRequest,
        trace_id: str,
        started_at: float,
        code: str,
        safe_message: str,
        error_class: ErrorClass,
        retryable: bool = False,
        upstream_status_code: int | None = None,
        route: B14RouteMetadata | None = None,
        usage: UsageMetadata | None = None,
        chunk_model: str | None = None,
    ) -> ExecutionRuntimeError:
        status = (
            RunStatus.TIMEOUT
            if error_class is ErrorClass.PROVIDER_TIMEOUT
            else RunStatus.FAILED
        )
        return ExecutionRuntimeError(
            code,
            safe_message,
            metadata=self._metadata(
                request=request,
                trace_id=trace_id,
                status=status,
                started_at=started_at,
                route=route,
                usage=usage,
                chunk_model=chunk_model,
                error_class=error_class,
            ),
            retryable=retryable,
            upstream_status_code=upstream_status_code,
        )

    async def _stream_b14_request(
        self, request: Any, b14_request: B14ChatRequest
    ) -> AsyncIterator[StreamingExecutionEvent]:
        started_at = self._clock()
        trace_id = request.trace_id or f"run_{uuid.uuid4().hex[:24]}"

        if request.agent.allowed_tools:
            metadata = self._metadata(
                request=request,
                trace_id=trace_id,
                status=RunStatus.POLICY_BLOCKED,
                started_at=started_at,
                error_class=ErrorClass.POLICY_BLOCKED,
            )
            raise ExecutionRuntimeError(
                "native_tools_unsupported",
                "Model-native tool execution is not available in the current B14 contract.",
                metadata=metadata,
            )

        try:
            # B7: the retired auto id never reaches the stream client — request
            # validation refuses it upstream, so every streamed route is manual.
            iterator = self._b14_stream_client.stream(b14_request)
        except Exception:
            metadata = self._metadata(
                request=request,
                trace_id=trace_id,
                status=RunStatus.FAILED,
                started_at=started_at,
                error_class=ErrorClass.INTERNAL_ERROR,
            )
            raise ExecutionRuntimeError(
                "execution_failed",
                "Model streaming execution failed.",
                metadata=metadata,
            ) from None

        answer_parts: list[str] = []
        thought_filter = ThoughtFilter()
        last_route = B14RouteMetadata()
        last_usage = UsageMetadata()
        last_model: str | None = None
        last_finish_reason: str | None = None
        saw_done = False
        saw_tool_call = False

        try:
            async for event in iterator:
                if not isinstance(event, B14StreamEvent):
                    raise self._runtime_error(
                        request=request,
                        trace_id=trace_id,
                        started_at=started_at,
                        code="invalid_stream_event",
                        safe_message="Model streaming execution returned an invalid event contract.",
                        error_class=ErrorClass.PROVIDER_BAD_RESPONSE,
                        route=last_route,
                        usage=last_usage,
                        chunk_model=last_model,
                    )

                if event.route != B14RouteMetadata():
                    last_route = event.route
                if _has_usage(event.usage):
                    last_usage = event.usage
                if event.model is not None:
                    last_model = event.model
                if event.finish_reason is not None:
                    last_finish_reason = event.finish_reason

                if event.done:
                    if saw_done:
                        raise self._runtime_error(
                            request=request,
                            trace_id=trace_id,
                            started_at=started_at,
                            code="invalid_stream_event",
                            safe_message="Model streaming execution returned duplicate completion.",
                            error_class=ErrorClass.PROVIDER_BAD_RESPONSE,
                            route=last_route,
                            usage=last_usage,
                            chunk_model=last_model,
                        )
                    saw_done = True
                    tail = thought_filter.feed("", final=True)
                    if tail:
                        answer_parts.append(tail)
                        yield StreamingExecutionEvent(
                            delta_content=tail, answer=None, finish_reason=None,
                            route=last_route,
                            metadata=self._metadata(
                                request=request, trace_id=trace_id, status=RunStatus.MODEL_RUNNING,
                                started_at=started_at, route=last_route, usage=last_usage,
                                chunk_model=last_model,
                            ),
                            done=False,
                        )
                    answer = "".join(answer_parts).strip()
                    if not answer and not (
                        b14_request.tools
                        and saw_tool_call
                        and last_finish_reason == "tool_calls"
                    ):
                        raise self._runtime_error(
                            request=request,
                            trace_id=trace_id,
                            started_at=started_at,
                            code="empty_upstream_answer",
                            safe_message=_safe_message_for_b14("empty_upstream_answer"),
                            error_class=ErrorClass.PROVIDER_BAD_RESPONSE,
                            route=last_route,
                            usage=last_usage,
                            chunk_model=last_model,
                        )
                    yield StreamingExecutionEvent(
                        delta_content=None,
                        answer=answer,
                        finish_reason=last_finish_reason,
                        route=last_route,
                        metadata=self._metadata(
                            request=request,
                            trace_id=trace_id,
                            status=RunStatus.COMPLETED,
                            started_at=started_at,
                            route=last_route,
                            usage=last_usage,
                            chunk_model=last_model,
                        ),
                        done=True,
                        answer_truncated=thought_filter.truncated,
                    )
                    return

                if event.delta_content or event.delta_thought or event.tool_call is not None:
                    safe_delta = thought_filter.feed(event.delta_content) if event.delta_content else None
                    if safe_delta:
                        answer_parts.append(safe_delta)
                    if event.tool_call is not None:
                        saw_tool_call = True
                    if not safe_delta and event.delta_thought is None and event.tool_call is None:
                        continue
                    yield StreamingExecutionEvent(
                        delta_content=safe_delta or None,
                        answer=None,
                        finish_reason=event.finish_reason,
                        route=last_route,
                        metadata=self._metadata(
                            request=request,
                            trace_id=trace_id,
                            status=RunStatus.MODEL_RUNNING,
                            started_at=started_at,
                            route=last_route,
                            usage=last_usage,
                            chunk_model=last_model,
                        ),
                        done=False,
                        tool_call=event.tool_call,
                        delta_thought=event.delta_thought,
                    )

            if not saw_done:
                raise self._runtime_error(
                    request=request,
                    trace_id=trace_id,
                    started_at=started_at,
                    code="malformed_upstream",
                    safe_message=_safe_message_for_b14("malformed_upstream"),
                    error_class=ErrorClass.PROVIDER_BAD_RESPONSE,
                    route=last_route,
                    usage=last_usage,
                    chunk_model=last_model,
                )
        except ExecutionRuntimeError:
            raise
        except B14ExecutionError as exc:
            raise self._runtime_error(
                request=request,
                trace_id=trace_id,
                started_at=started_at,
                code=exc.code,
                safe_message=_safe_message_for_b14(exc.code),
                error_class=_error_class_for_b14(exc.code),
                retryable=exc.retryable,
                upstream_status_code=exc.upstream_status_code,
                route=last_route,
                usage=last_usage,
                chunk_model=last_model,
            ) from None
        except Exception:
            raise self._runtime_error(
                request=request,
                trace_id=trace_id,
                started_at=started_at,
                code="execution_failed",
                safe_message="Model streaming execution failed.",
                error_class=ErrorClass.INTERNAL_ERROR,
                route=last_route,
                usage=last_usage,
                chunk_model=last_model,
            ) from None
        finally:
            aclose = getattr(iterator, "aclose", None)
            if callable(aclose):
                await aclose()

    async def stream(
        self, request: ExecutionRequest
    ) -> AsyncIterator[StreamingExecutionEvent]:
        if not isinstance(request, ExecutionRequest):
            raise ValueError("request must be ExecutionRequest")

        started_at = self._clock()
        trace_id = request.trace_id or f"run_{uuid.uuid4().hex[:24]}"

        try:
            system_instruction = _compose_system_instruction(request, self._wall_clock)
            model, temperature, routing = _normalize_model_policy(request.agent)
            # Same validated native contract as the non-streaming lane, so a
            # customer's explicit level reaches the provider identically in SSE
            # and JSON shapes (#3977).
            model_parameters = _native_model_parameters(request.agent)
            messages = request.messages
            if system_instruction is not None:
                messages = ({"role": "system", "content": system_instruction}, *messages)
            b14_request = B14ChatRequest(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=request.agent.max_tokens,
                routing=routing,
                model_parameters=model_parameters,
                tools=request.tools,
                tool_choice=request.tool_choice,
            )
        except ValueError:
            metadata = self._metadata(
                request=request,
                trace_id=trace_id,
                status=RunStatus.REJECTED,
                started_at=started_at,
                error_class=ErrorClass.INPUT_ERROR,
            )
            raise ExecutionRuntimeError(
                "invalid_execution_request",
                "Execution request or agent model policy is invalid.",
                metadata=metadata,
            ) from None
        iterator = self._stream_b14_request(request, b14_request)
        try:
            async for event in iterator:
                yield event
        finally:
            await iterator.aclose()
