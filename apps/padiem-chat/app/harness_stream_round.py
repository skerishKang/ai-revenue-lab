"""#9615 3차: model-stream round consumption moved out of chat_routes.

One round runs until its first visible delta, a tool call, or a terminal
empty/error. The caller (chat_routes body_iterator) frames the yielded
(event, payload) tuples as SSE and maps held outcomes to its failure
frames. Keeping this in its own module holds chat_routes under its size
cap while the turn-end continuation loop re-enters it per round.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, NamedTuple

from .b14_client import ChatRuntimeError
from .chat_stream_timing import ended_in_error
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


class RoundFailure(NamedTuple):
    """글이 오기 전에 끝난 차례: 화면 오류 코드, 문구, 글이 있었는지, 기록에 남길 갈래."""

    code: str
    message: str | None
    started: bool
    ending: str


def round_failure(held: dict[str, Any], *, started: bool) -> RoundFailure | None:
    """What a round that never reached its first text ended with, or None."""
    if (error := held.get("error")) is not None:
        return RoundFailure(error.code, error.user_message, started, "model_refused")
    if held.get("generic_error"):
        return RoundFailure("upstream_route_error", "답변을 불러오지 못했습니다. 다시 시도해 주세요.", False, "model_call_broke")
    if held.get("empty"):
        return RoundFailure("empty_upstream_answer", None, started, "empty_answer")
    return None


async def consume_first_visible(stream, timing, held, marks):
    """Yield ("thought", payload) frames until the round's first event.

    held gains exactly one outcome: "tool_call", "first_delta", "empty",
    "error" (a ChatRuntimeError), or "generic_error". marks tracks the
    first-token timing mark across rounds. Cancellation propagates.
    """
    while True:
        try:
            event = await anext(stream)
        except StopAsyncIteration:
            ended_in_error(timing, "empty_answer")
            held["empty"] = True
            return
        except ChatRuntimeError as exc:
            ended_in_error(timing, "model_refused")
            held["error"] = exc
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_swallowed_failure(_LOG, event="harness_stream_round", stage="first_event", exc=exc)
            ended_in_error(timing, "model_call_broke")
            held["generic_error"] = True
            return
        candidate = getattr(event, "tool_call", None)
        if candidate is not None:
            if getattr(event, "delta_thought", None):
                if not marks["first_byte_marked"]:
                    marks["first_byte_marked"] = True
                    timing.mark("first_token")
                yield ("thought", {"text": event.delta_thought})
            held["tool_call"] = candidate
            return
        if getattr(event, "delta_thought", None):
            if not marks["first_byte_marked"]:
                marks["first_byte_marked"] = True
                timing.mark("first_token")
            yield ("thought", {"text": event.delta_thought})
            continue
        if event.delta_content:
            held["first_delta"] = event.delta_content
            marks["first_byte_marked"] = True
            timing.mark("first_token")
            return
        if event.done:
            ended_in_error(timing, "empty_answer")
            held["empty"] = True
            return
