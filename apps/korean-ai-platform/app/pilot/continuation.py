"""Per-attempt answer continuation. Only fresh text commits a candidate."""
import re
from collections import deque
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace

from .catalog import get_catalog_by_id
from .errors import PilotError
from .stream_types import StreamEvent
from .upstream_answer_contract import UpstreamEmptyAnswer, require_completed_text_answer


# One tail, at most 16 KiB of UTF-8 text. Bounds both the ambiguous SSE
# prefix buffer and the work of finding the longest exact overlap per attempt.
MAX_CONTINUATION_CHARS = 4096  # tier-limit-keep: 4 bound per-attempt overlap work and buffering


def validate_partial(value: object) -> str:
    if isinstance(value, str):
        if len(value) > MAX_CONTINUATION_CHARS:
            raise PilotError(
                code="continuation_too_long", message="Send a shorter answer tail.", status_code=422,
            )
        if value.strip():
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                pass
            else:
                return value
    raise PilotError(
        code="invalid_continuation", message="Expected nonblank Unicode text.", status_code=422,
    )


def messages_for(body: dict, model_id: str | None = None) -> list:
    messages = body["messages"]
    partial = body.get("business14", {}).get("continuation")
    if not partial:
        return messages
    # Only an explicit capability on the actual managed candidate counts.
    # No inference from a protocol, family name, or user-supplied model.
    model = get_catalog_by_id(model_id) if model_id else None
    turns = [*messages, {"role": "assistant", "content": partial}]
    if "assistant_prefill" not in getattr(model, "capabilities", ()):
        turns.append({
            "role": "user",
            "content": "바로 앞 답변의 마지막 글자 뒤에서 이어서 쓰세요. 앞부분을 반복하거나 "
                       "설명을 덧붙이지 말고, 끊긴 문장과 서식을 유지해 새 부분만 출력하세요.",
        })
    return turns


MIN_ECHO_CHARS = 2  # tier-limit-keep: 2 preserve single-character joins but allow short repeated words


def _echo_starts(partial: str) -> Iterator[int]:
    """Longest suffix first, starting at a word rather than inside one.

    Require two word characters: a final syllable plus punctuation or spacing
    is still ambiguous. Prefill uses the same evidence as instructed replies:
    the prompt format alone cannot guarantee that an exact echo is absent.
    """
    tail = deque(re.finditer(r"\w", partial), maxlen=MIN_ECHO_CHARS)
    if len(tail) < MIN_ECHO_CHARS:
        return
    last_start = tail[0].start()
    for match in re.finditer(r"(?<!\w)\w", partial):
        if match.start() > last_start:
            break
        yield match.start()


def fresh_text(partial: str, text: str) -> str:
    for start in _echo_starts(partial):
        size = len(partial) - start
        if size <= len(text) and text.startswith(partial[start:]):
            return text[size:]
    return text


def trim_completed(body: dict, data: dict) -> None:
    partial = body.get("business14", {}).get("continuation")
    if not partial:
        return
    tools = bool(body.get("tools"))
    require_completed_text_answer(data, allow_tool_calls=tools)
    message = data["choices"][0]["message"]
    if message.get("content"):
        message["content"] = fresh_text(partial, message["content"])
        require_completed_text_answer(data, allow_tool_calls=tools)


async def trim_stream(source: AsyncIterator[StreamEvent], partial: str) -> AsyncIterator[StreamEvent]:
    pending = ""
    candidates = list(_echo_starts(partial))
    resolved = visible = False
    try:
        async for event in source:
            if event.delta_content and not resolved:
                offset = len(pending)
                pending += event.delta_content
                # Only an unfinished eligible suffix can justify reading ahead.
                candidates = [
                    start for start in candidates
                    if start + len(pending) < len(partial)
                    and partial.startswith(event.delta_content, start + offset)
                ]
                if candidates:
                    event = replace(event, delta_content=None, signature=None)
                else:
                    text = fresh_text(partial, pending)
                    if text != event.delta_content:
                        event = replace(event, delta_content=text, signature=None)
                    pending = ""
                    resolved = True
            if pending and (event.done or event.finish_reason or event.tool_call):
                text = fresh_text(partial, pending)
                pending = ""
                resolved = True
                if text:
                    visible = bool(text.strip())
                    yield StreamEvent(delta_content=text, continuation=True)
            if event.tool_call or (event.delta_content and event.delta_content.strip()):
                visible = True
            if event.done and not visible:
                raise UpstreamEmptyAnswer(event.finish_reason, streamed=True)
            yield replace(event, continuation=True)
    finally:
        close = getattr(source, "aclose", None)
        if close:
            await close()
