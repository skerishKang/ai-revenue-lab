"""#9615 3차: model-stream round consumption moved out of chat_routes.

One round runs until its first visible delta, a tool call, or a terminal
empty/error. The caller (chat_routes body_iterator) frames the yielded
(event, payload) tuples as SSE and maps held outcomes to its failure
frames. Keeping this in its own module holds chat_routes under its size
cap while the turn-end continuation loop re-enters it per round.
"""

from __future__ import annotations

import asyncio

from .b14_client import ChatRuntimeError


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
            timing.set_outcome("error")
            held["empty"] = True
            return
        except ChatRuntimeError as exc:
            timing.set_outcome("error")
            held["error"] = exc
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            timing.set_outcome("error")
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
            timing.set_outcome("error")
            held["empty"] = True
            return
