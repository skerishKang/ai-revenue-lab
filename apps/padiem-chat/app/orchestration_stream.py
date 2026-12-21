"""일반 답변의 서버 스트리밍(#6742).

플래그(``PADIEM_CHAT_ORCHESTRATION_STREAM``, 기본 off)가 켜져 있고 요청이 스트림을
요청했을 때만 NDJSON으로 답한다. 꺼져 있으면 라우트는 지금과 같은 JSON을 그대로 쓴다.

줄 형식(한 줄에 JSON 하나, UTF-8):
  {"type":"meta","stream":true}
  {"type":"delta","text":"…"}            (1개 이상)
  {"type":"done","done":true,…}          (정확히 1개, 저장 뒤)
  {"type":"error","code":"…"}            (실패 시 1개)

저장 정책: 검증된 완료 결과에서만, done 직전에 한 번 저장한다. 스트림이 중간에
끊기면(브라우저 절단·엔진 중단) 저장하지 않는다 — 지금 JSON 경로가 실패하면
저장하지 않는 것과 같다. 부분 저장은 하지 않는다.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from typing import Any, AsyncIterator

from padiem_ai_core.tier_limits import MEMBER_LIMITS

from .orchestration_bridge import B62OrchestrationError
from .journal_host import ensure_journal_visible
from .orchestration_timing import OrchestrationTiming
from .swallowed_failure_log import log_swallowed_failure
from .worker_config import binding_value

STREAM_FLAG_ENV = "PADIEM_CHAT_ORCHESTRATION_STREAM"
STREAM_USERS_ENV = "PADIEM_CHAT_ORCHESTRATION_STREAM_USERS"
STREAM_FIRST_TOKEN_TIMEOUT_ENV = "BUSINESS14_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS"
STREAM_IDLE_TIMEOUT_ENV = "BUSINESS14_STREAM_IDLE_TIMEOUT_SECONDS"
NDJSON_MEDIA_TYPE = "application/x-ndjson"


def _positive_seconds(name: str, fallback: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return float(fallback)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(fallback)
    return value if math.isfinite(value) and value > 0 else float(fallback)


def stream_timeout_policy(
    first_token_default: float = MEMBER_LIMITS.provider_stream_first_token_seconds,
    idle_default: float = MEMBER_LIMITS.provider_idle_seconds,
) -> tuple[float, float]:
    """#10202: the same streaming contract as /api/chat/stream.

    Before the first visible token Chat waits the B14 streaming first-token
    budget (120s by default). After it, only the gap between records bounds the
    stream, so a reply that keeps arriving is never cut by a total wall.
    """
    return (
        _positive_seconds(STREAM_FIRST_TOKEN_TIMEOUT_ENV, first_token_default),
        _positive_seconds(STREAM_IDLE_TIMEOUT_ENV, idle_default),
    )

_LOG = logging.getLogger("padiem_chat.orchestration_stream")

PROGRESS_EVENT_KINDS = frozenset({
    "run_started",
    "context_prepared",
    "plan_created",
    "tool_started",
    "tool_completed",
    "tool_failed",
    "retry_started",
    "retry_completed",
    "answer_started",
})
PC_PROGRESS_STAGES = frozenset({"accepted", "picked_up", "executing", "result"})
PROGRESS_KINDS = PROGRESS_EVENT_KINDS | {"pc_progress", "heartbeat"}
HEARTBEAT_MIN_INTERVAL_SECONDS = 5.0

_WEB_TOOL_IDS = frozenset({"web_search", "search_web"})
_PC_TOOL_IDS = frozenset({
    "pc_tool", "query_drives", "files_list", "files", "files_write", "files_edit",
    "files_search_contents", "files_info", "files_chunk", "browser",
    "claw.pc.query_drives", "claw.pc.list_files", "claw.pc.read_file", "claw.pc.write_file",
    "claw.pc.browser_open", "claw.pc.browser_read", "claw.pc.browser_screenshot", "claw.pc.browser_act",
})


def _elapsed_ms(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _progress_label(kind: str, *, stage: str | None = None, tool_name: Any = None) -> str:
    tool_id = tool_name if isinstance(tool_name, str) else ""
    if kind == "tool_started":
        if tool_id in _WEB_TOOL_IDS:
            return "웹 검색을 하는 중이에요"
        if tool_id in _PC_TOOL_IDS:
            # PR1.1 (나): selection is not execution. The PC row stays in its
            # preparing wording until a dispatch exists (pc_progress) or the
            # tool completes, so a pre-dispatch failure never reads as PC work.
            return "PC 작업을 준비하는 중이에요"
        return "도구를 사용하는 중이에요"
    if kind == "tool_completed":
        if tool_id in _WEB_TOOL_IDS:
            return "웹 검색을 마쳤어요"
        if tool_id in _PC_TOOL_IDS:
            return "PC 작업을 마쳤어요"
        return "도구 사용을 마쳤어요"
    if kind == "tool_failed":
        if tool_id in _WEB_TOOL_IDS:
            return "웹 검색을 하지 못했어요"
        if tool_id in _PC_TOOL_IDS:
            return "PC 작업을 하지 못했어요"
        return "도구 작업을 하지 못했어요"
    if kind == "retry_started":
        return "다시 시도하는 중이에요"
    if kind == "retry_completed":
        return "다시 시도했어요"
    if kind == "answer_started":
        return "답변을 만드는 중이에요"
    if kind == "run_started":
        return "질문을 확인하는 중이에요"
    if kind == "context_prepared":
        return "질문을 확인하는 중이에요"
    if kind == "plan_created":
        return "답변 방향을 정리하는 중이에요"
    if kind == "pc_progress":
        return {
            "accepted": "PC 요청을 받았어요",
            "picked_up": "PC가 작업을 시작했어요",
            "executing": "PC 작업을 하는 중이에요",
            "result": "PC 결과를 확인했어요",
        }[stage or ""]
    return "작업 중"


# PR1.1 (나): the one label a caller may pin instead of the catalog default.
# A PC window that ended with no dispatch visible at the check reads as an
# unconfirmed result, matching the notice copy the same lane sends as the
# delta; a late dispatch may still exist.
_PROGRESS_LABEL_OVERRIDES = {
    "tool_failed": frozenset({"PC 작업 결과를 확인하지 못했어요"}),
}


class ProgressFrameBuilder:
    """Project Engine progress records to a small, public-safe Chat frame."""

    def __init__(self, *, clock=None) -> None:
        self._clock = clock or time.monotonic
        self._sequence = 0
        self._last_heartbeat_at: float | None = None

    def frame(
        self,
        kind: str,
        *,
        stage: str | None = None,
        elapsed_ms: Any = None,
        tool_name: Any = None,
        label: str | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(kind, str) or kind not in PROGRESS_KINDS:
            return None
        if kind == "pc_progress":
            if not isinstance(stage, str) or stage not in PC_PROGRESS_STAGES:
                return None
        elif stage is not None:
            return None
        if label is not None and label not in _PROGRESS_LABEL_OVERRIDES.get(kind, frozenset()):
            return None
        self._sequence += 1
        frame: dict[str, Any] = {
            "type": "progress",
            "kind": kind,
            "sequence": self._sequence,
            "label": label if label is not None
            else _progress_label(kind, stage=stage, tool_name=tool_name),
        }
        if stage is not None:
            frame["stage"] = stage
        safe_elapsed = _elapsed_ms(elapsed_ms)
        if safe_elapsed is not None:
            frame["elapsed_ms"] = safe_elapsed
        return frame

    def from_engine_record(self, record: Any) -> dict[str, Any] | None:
        if not isinstance(record, dict):
            return None
        event = record.get("event")
        if isinstance(event, dict):
            kind = event.get("kind")
            if not isinstance(kind, str) or kind not in PROGRESS_EVENT_KINDS:
                return None
            metadata = event.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            tool_name = metadata.get("tool_id") or metadata.get("tool_name")
            return self.frame(kind, tool_name=tool_name)

        pc_progress = record.get("pc_progress")
        if isinstance(pc_progress, dict):
            return self.frame(
                "pc_progress",
                stage=pc_progress.get("stage"),
                elapsed_ms=pc_progress.get("elapsed_ms"),
            )

        heartbeat = record.get("heartbeat")
        if isinstance(heartbeat, dict):
            now = self._clock()
            if (
                self._last_heartbeat_at is not None
                and now - self._last_heartbeat_at < HEARTBEAT_MIN_INTERVAL_SECONDS
            ):
                return None
            self._last_heartbeat_at = now
            return self.frame("heartbeat", elapsed_ms=heartbeat.get("elapsed_ms"))
        return None


def orchestration_stream_enabled(source: Any) -> bool:
    """서버가 소유한 스위치. 바인딩(Worker)과 환경변수(local host)를 같은 값으로 읽는다."""
    value = binding_value(source, STREAM_FLAG_ENV)
    return (value.strip() if isinstance(value, str) else "").lower() in {"1", "true", "on"}


def orchestration_stream_users(source: Any) -> frozenset[str]:
    """Comma-separated Chat product user ids from the server-owned binding.

    A missing, unreadable, or non-string value is an empty allowlist: startup
    must never fail on a malformed value. Entries are trimmed and deduplicated;
    empty entries are ignored.
    """
    value = binding_value(source, STREAM_USERS_ENV)
    if not isinstance(value, str):
        return frozenset()
    return frozenset(
        item.strip() for item in value.split(",") if item.strip()
    )


def stream_on_for(
    enabled: bool,
    users: frozenset[str] | set[str],
    user_id: str | None,
    is_guest: bool,
) -> bool:
    """Per-request decision for one caller.

    The global switch wins for everyone. With it off, only a signed-in user in
    the allowlist gets streaming; a guest is never enabled by the allowlist.
    """
    if enabled:
        return True
    if is_guest or not isinstance(user_id, str):
        return False
    candidate = user_id.strip()
    return bool(candidate) and candidate in users


def wants_ndjson(raw: Any, accept: str | None) -> bool:
    """브라우저가 스트림을 요청했는가. 본문 ``stream: 1`` 또는 NDJSON Accept 헤더."""
    if isinstance(raw, dict):
        flag = raw.get("stream")
        if flag is True or flag == 1:
            return True
        if isinstance(flag, str) and flag.strip().lower() in {"1", "true"}:
            return True
    return NDJSON_MEDIA_TYPE in (accept or "").lower()


def line(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _first_token_record(record: Any) -> bool:
    """Whether one Engine record carries the first visible thought/answer text."""
    if not isinstance(record, dict):
        return False
    for key in ("thought_delta", "text_delta"):
        block = record.get(key)
        if isinstance(block, dict):
            delta = block.get("delta")
            if isinstance(delta, str) and delta:
                return True
    return False


async def _bounded_records(
    stream: Any,
    *,
    first_token_seconds: float | None,
    idle_seconds: float | None,
) -> AsyncIterator[Any]:
    """Yield answer records under the streaming phase contract (#10202).

    Before the first visible token the caller's first-token budget is one
    deadline (the 120s value #10211 uses for /api/chat/stream). After that the
    clock is only the gap between records: a reply that keeps arriving is never
    cut by a total wall, while a stalled stream still raises TimeoutError.
    """
    iterator = stream.__aiter__()
    first_deadline = (
        time.monotonic() + first_token_seconds
        if first_token_seconds is not None else None
    )
    first_token_seen = False
    while True:
        if not first_token_seen:
            if first_deadline is None:
                try:
                    record = await iterator.__anext__()
                except StopAsyncIteration:
                    return
            else:
                remaining = first_deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                try:
                    record = await asyncio.wait_for(iterator.__anext__(), timeout=remaining)
                except StopAsyncIteration:
                    return
        else:
            try:
                if idle_seconds is None:
                    record = await iterator.__anext__()
                else:
                    record = await asyncio.wait_for(iterator.__anext__(), timeout=idle_seconds)
            except StopAsyncIteration:
                return
        if _first_token_record(record):
            first_token_seen = True
        yield record


async def ndjson_answer(
    *,
    bridge: Any,
    stream_kwargs: dict[str, Any],
    buffered_kwargs: dict[str, Any],
    timing: OrchestrationTiming,
    on_completed: Any,
    timeout_seconds: float | None = None,
    idle_seconds: float | None = None,
    on_incomplete: Any = None,
    notice_language: str | None = None,
) -> AsyncIterator[bytes]:
    """엔진 NDJSON을 브라우저 NDJSON으로 옮긴다.

    엔진이 스트림을 주지 못하면(첫 조각 전 실패) 같은 요청을 완성 응답으로 한 번 더
    보내 한 덩어리 delta로 대체한다. 첫 delta 뒤의 실패는 다시 보내지 않는다 —
    같은 답변을 두 번 쓰지 않기 위해서다. #10202: 첫 글자 전에는 first-token
    예산만 보고, 첫 글자 뒤에는 기록 사이 공백(idle)만 본다. 전체 벽으로는
    끊지 않는다; 멈추면 정해진 공백 뒤 기존 한국어 시간 초과 코드만 보낸다.
    """
    default_first_token, default_idle = stream_timeout_policy()
    if timeout_seconds is None:
        timeout_seconds = default_first_token
    if idle_seconds is None:
        idle_seconds = default_idle
    started_at = time.monotonic()
    text_seen = False
    first_byte_seen = False
    answer_started = False
    result = None
    parts: list[str] = []
    progress = ProgressFrameBuilder()

    async def _incomplete(code: str, started: bool) -> dict[str, Any]:
        # #9673: 끝까지 못 받은 턴을 호출부가 저장한다(부분 답 또는 실패 턴).
        # #10034: 그 저장까지 실패하면 안내 필드를 오류 프레임에 실어 돌려준다.
        if on_incomplete is None:
            return {}
        try:
            extra = await on_incomplete("".join(parts), code, started)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="orchestration_stream",
                stage="incomplete_hook", exc=exc)
            # #10210: the save hook itself failed, so the error frame still
            # carries the save notice the browser shows.
            from .chat_failed_turn import save_failed_notice_fields

            return save_failed_notice_fields(language=notice_language)
        return dict(extra) if isinstance(extra, dict) else {}
    try:
        yield line({"type": "meta", "stream": True})
        stream = bridge.start_stream(**stream_kwargs)
        try:
            async for record in _bounded_records(
                stream, first_token_seconds=timeout_seconds, idle_seconds=idle_seconds,
            ):
                if not isinstance(record, dict):
                    continue
                if "thought_delta" in record:
                    delta = (record.get("thought_delta") or {}).get("delta")
                    if isinstance(delta, str) and delta:
                        if not first_byte_seen:
                            first_byte_seen = True
                            timing.mark("first_token")
                        yield line({"type": "thought", "text": delta})
                    continue
                if "text_delta" in record:
                    delta = (record.get("text_delta") or {}).get("delta")
                    if isinstance(delta, str) and delta:
                        if not first_byte_seen:
                            first_byte_seen = True
                            timing.mark("first_token")
                        if not answer_started:
                            answer_started = True
                            started = progress.frame("answer_started")
                            if started is not None:
                                yield line(started)
                        text_seen = True
                        parts.append(delta)
                        yield line({"type": "delta", "text": delta})
                    continue
                progress_frame = progress.from_engine_record(record)
                if progress_frame is not None:
                    yield line(progress_frame)
                if any(key in record for key in ("event", "pc_progress", "heartbeat")):
                    continue
                if "result" in record:
                    result = record["result"]
                    break
        except asyncio.TimeoutError:
            extra = await _incomplete("upstream_timeout", text_seen)
            yield line({"type": "error", "code": "upstream_timeout", **extra})
            return
        except B62OrchestrationError as exc:
            if exc.code in {"upstream_timeout", "timeout"}:
                extra = await _incomplete("upstream_timeout", text_seen)
                yield line({"type": "error", "code": "upstream_timeout", **extra})
                return
            if text_seen:
                extra = await _incomplete(exc.code, True)
                yield line({"type": "error", "code": exc.code, **extra})
                return
            # A non-timeout Engine refusal before the first token keeps the
            # existing one-shot buffered fallback.
            ensure_journal_visible(_LOG)
            ensure_journal_visible(_LOG)
            _LOG.info("orchestration_stream_fallback stage=start")
        except Exception:
            if text_seen:
                extra = await _incomplete("invalid_engine_stream", True)
                yield line({"type": "error", "code": "invalid_engine_stream", **extra})
                return
            # 스트림을 못 받았다: 아래 완성 응답 경로로 대체한다.
            _LOG.info("orchestration_stream_fallback stage=start")
        finally:
            close = getattr(stream, "aclose", None)
            if callable(close):
                try:
                    await close()
                except Exception as exc:
                    log_swallowed_failure(
                        _LOG, event="orchestration_stream",
                        stage="stream_close", exc=exc)
        if result is None:
            if first_byte_seen:
                wait_seconds = idle_seconds
            else:
                wait_seconds = timeout_seconds - (time.monotonic() - started_at)
                if wait_seconds <= 0:
                    yield line({"type": "error", "code": "upstream_timeout"})
                    return
            result = await asyncio.wait_for(
                bridge.start(**buffered_kwargs), timeout=wait_seconds,
            )
        orchestration_data = getattr(result, "orchestration", None)
        if (
            isinstance(orchestration_data, dict)
            and orchestration_data.get("approval_pause") is not None
        ):
            timing.mark("engine")
            yield line(
                {
                    "type": "orchestration_pause",
                    "orchestration": dict(orchestration_data),
                }
            )
            return
        answer = getattr(result, "answer", None)
        if not isinstance(answer, str) or not answer:
            extra = await _incomplete("engine_execution_failed", text_seen)
            yield line({"type": "error", "code": "engine_execution_failed", **extra})
            return
        if not text_seen:
            if not first_byte_seen:
                timing.mark("first_token")
            if not answer_started:
                answer_started = True
                started = progress.frame("answer_started")
                if started is not None:
                    yield line(started)
            parts.append(answer)
            yield line({"type": "delta", "text": answer})
        timing.mark("engine")
        fields = await on_completed(result)
        timing.mark("save")
        yield line({"type": "done", "done": True, **dict(fields or {})})
    except (asyncio.CancelledError, GeneratorExit):
        await _incomplete("cancelled", text_seen)
        raise
    except asyncio.TimeoutError:
        extra = await _incomplete("upstream_timeout", text_seen)
        yield line({"type": "error", "code": "upstream_timeout", **extra})
    except B62OrchestrationError as exc:
        extra = await _incomplete(exc.code, text_seen)
        yield line({"type": "error", "code": exc.code, **extra})
    except Exception:
        # 원인 문자열·본문은 내보내지 않는다. 코드만 닫힌 어휘로 보낸다.
        extra = await _incomplete("engine_execution_failed", text_seen)
        yield line({"type": "error", "code": "engine_execution_failed", **extra})
    finally:
        timing.emit()


__all__ = [
    "HEARTBEAT_MIN_INTERVAL_SECONDS",
    "NDJSON_MEDIA_TYPE",
    "PC_PROGRESS_STAGES",
    "PROGRESS_EVENT_KINDS",
    "PROGRESS_KINDS",
    "ProgressFrameBuilder",
    "STREAM_FLAG_ENV",
    "STREAM_FIRST_TOKEN_TIMEOUT_ENV",
    "STREAM_IDLE_TIMEOUT_ENV",
    "STREAM_USERS_ENV",
    "line",
    "ndjson_answer",
    "orchestration_stream_enabled",
    "orchestration_stream_users",
    "stream_on_for",
    "stream_timeout_policy",
    "wants_ndjson",
]
