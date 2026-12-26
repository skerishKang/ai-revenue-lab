"""Show the last answer of a read-only PC turn while the model is still writing it.

The step model answers with one JSON object: the next tool, or the end with the answer inside. This
module reads that object as it arrives and hands on the answer's own text, and only that:

* not a character before the object has said ``"action":"complete"`` and opened its answer. From there on
  it can no longer become a tool step: an object that contradicts itself is refused as a whole;
* only what the finished answer will begin with. Text the last step may still change (a tool name, a
  capture mark, white space at the end) stays back and comes with the finished answer.

The request, its admission, its usage and its result are the ordinary JSON ones. A caller that accepts
NDJSON gets the same result behind the text; a turn that never shows text is answered exactly as before.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from contextvars import ContextVar
import json
import logging
import re
from types import SimpleNamespace
from typing import Any

from padiem_ai_core.b14_execution import B14ExecutionError
from padiem_ai_core.thought_filter import ThoughtFilter

from app.service import ServiceResponse
from app.swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: What a caller accepts to be shown the answer while it is written.
ANSWER_CONTENT_TYPE = "application/x-ndjson"

#: Listing, finding by name and reading. Every other tool keeps its answer until it was checked.
_READ_TOOLS = frozenset({
    "claw.pc.query_drives", "claw.pc.list_files", "claw.pc.search_files",
    "claw.pc.read_file", "claw.pc.read_file_chunk",
})
_ANSWER_OPENS = re.compile(r'\{\s*"action"\s*:\s*"complete"\s*,\s*"answer"\s*:\s*"')
#: One escape of a JSON string: a short one, or \uXXXX, whose pair half is only read with its other half.
_SHORT_ESCAPE = re.compile(r'\\(["\\/bfnrt])')
_UNICODE_ESCAPE = re.compile(r"\\u((?![dD][89a-fA-F])[0-9a-fA-F]{4})")
_PAIR_ESCAPE = re.compile(r"\\u([dD][89abAB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})")
#: What may still become one of them when more has arrived.
_ESCAPE_BEGINS = re.compile(
    r"\\(?:u(?:[0-9a-fA-F]{0,3}|[dD][89abAB][0-9a-fA-F]{2}(?:\\(?:u(?:[dD](?:[c-fC-F][0-9a-fA-F]?)?)?)?)?)?)?\Z")
_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
#: Beginnings the last step rewrites or removes (plain_user_answer, append_browser_facts).
_REWRITTEN = ("claw.pc.", "pc_shell_read", "pc_files_", "pc_output_", "[pc-browser-capture:")
#: The model server has no such route: nothing was asked of a model yet.
_NO_STREAM_ROUTE = frozenset({404, 405})


class AnswerSink:
    """Where one turn's text goes. A second attempt of the same turn never writes over the first."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.started = False

    def push(self, text: str) -> None:
        self.started = True
        self.queue.put_nowait(text)


ANSWER_SINK: ContextVar[AnswerSink | None] = ContextVar("pc_answer_sink", default=None)


def sink_for(driver: Any, observations: Sequence[Any]) -> AnswerSink | None:
    """The turn's sink when all it did on the PC was read, and every read is confirmed."""
    sink = ANSWER_SINK.get()
    if (sink is None or sink.started or not observations
            or getattr(driver, "_pc_gateway", None) is not None
            or getattr(driver, "_required_action", None) is not None):
        return None
    for row in observations:
        output = row.get("output") if isinstance(row, Mapping) else None
        if (not isinstance(output, Mapping) or row.get("tool_id") not in _READ_TOOLS
                or output.get("execution_confirmed") is not True):
            return None
    return sink


class CompletionReader:
    """Reads one step object as it arrives; ``feed`` returns the answer text that is certain by now."""

    def __init__(self) -> None:
        self._pending = ""
        self._open = False
        self._closed = False
        self._answer = ""
        self._shown = 0

    def feed(self, text: str) -> str:
        if self._closed:
            return ""
        self._pending += text
        if not self._open:
            brace = self._pending.find("{")
            opened = _ANSWER_OPENS.match(self._pending, brace) if brace >= 0 else None
            if opened is None:
                return ""
            self._open = True
            self._pending = self._pending[opened.end():]
        self._decode()
        certain = self._certain()
        fresh = certain[self._shown:]
        self._shown = max(self._shown, len(certain))
        return fresh

    def _decode(self) -> None:
        """Move the finished characters of the JSON string from the wire text to the answer."""
        text, at = self._pending, 0
        while at < len(text):
            char = text[at]
            if char == '"' or char < " ":
                self._closed = True  # the answer ended, or the string is broken
                break
            if char != "\\":
                self._answer += char
                at += 1
                continue
            value, size = _escape(text, at)
            if value is None:
                self._closed = True
                break
            if size == 0:
                break
            self._answer += value
            at += size
        self._pending = text[at:]

    def _certain(self) -> str:
        text = self._answer.lstrip()
        if text.startswith(("{", "[")):
            return ""
        for mark in _REWRITTEN:
            at = text.find(mark)
            if at >= 0:
                text = text[:at]
        held = max((size for mark in _REWRITTEN for size in range(1, len(mark))
                    if text.endswith(mark[:size])), default=0)
        return text[:len(text) - held].rstrip()


def _escape(text: str, at: int) -> tuple[str | None, int]:
    """(character, length) of the escape at ``at``; length 0 = not all here, None = not JSON."""
    if short := _SHORT_ESCAPE.match(text, at):
        return _ESCAPES[short[1]], len(short[0])
    if single := _UNICODE_ESCAPE.match(text, at):
        return chr(int(single[1], 16)), len(single[0])
    if pair := _PAIR_ESCAPE.match(text, at):
        high, low = int(pair[1], 16), int(pair[2], 16)
        return chr(0x10000 + ((high - 0xD800) << 10) + low - 0xDC00), len(pair[0])
    return ("" if _ESCAPE_BEGINS.match(text, at) else None), 0


async def read_step(stream_client: Any, completed_client: Any, request: Any, sink: AnswerSink) -> Any:
    """The model's whole step text, with the certain part of its answer shown on the way.

    One model call: only a server that has no such route is asked the ordinary way instead.
    """
    parts: list[str] = []
    usage = None
    thoughts, reader = ThoughtFilter(), CompletionReader()

    def take(text: str) -> None:
        if text:
            parts.append(text)
            if fresh := reader.feed(text):
                sink.push(fresh)

    events = stream_client.stream(request)
    try:
        async for event in events:
            if any(value is not None for value in event.usage.to_public_dict().values()):
                usage = event.usage
            if event.delta_content:
                take(thoughts.feed(event.delta_content))
        take(thoughts.feed("", final=True))
    except B14ExecutionError as exc:
        if parts or exc.upstream_status_code not in _NO_STREAM_ROUTE:
            raise
        return await completed_client.execute(request)
    finally:
        close = getattr(events, "aclose", None)
        if callable(close):
            await close()
    answer = "".join(parts).strip()
    if not answer:
        raise B14ExecutionError("empty_upstream_answer", "Business 14 returned an empty assistant answer.")
    return SimpleNamespace(answer=answer, usage=usage)


class LiveAnswer:
    """A running request whose first text is there: the text, then the ordinary result, as NDJSON."""

    def __init__(self, first: str, sink: AnswerSink, task: "asyncio.Task[ServiceResponse]") -> None:
        self.first, self.sink, self.task = first, sink, task

    async def iter_ndjson(self, _prepared: Any = None) -> AsyncIterator[str]:
        try:
            yield _text_line(self.first)
            while not self.task.done():
                text = asyncio.ensure_future(self.sink.queue.get())
                try:
                    await asyncio.wait({text, self.task}, return_when=asyncio.FIRST_COMPLETED)
                    if text.done():
                        yield _text_line(text.result())
                finally:
                    text.cancel()
            while not self.sink.queue.empty():
                yield _text_line(self.sink.queue.get_nowait())
            for line in _result_lines(self.task):
                yield line
        finally:
            if not self.task.done():
                # The reader left: the run ends as a cancelled one, and records itself as such.
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)


def _line(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"


def _text_line(text: str) -> str:
    return _line({"ok": True, "text_delta": {"delta": text}})


def _result_lines(task: "asyncio.Task[ServiceResponse]") -> list[str]:
    try:
        response = task.result()
        body = dict(response.body)
        if response.status_code == 200 and body.get("ok") is True:
            result = body["orchestration"]
            return [_line({"ok": True, "event": event}) for event in result["events"]] + [
                _line({"ok": True, "orchestration": result})]
        return [_line(body)]
    except (Exception, asyncio.CancelledError) as exc:
        log_swallowed_failure(_LOG, event="pc_answer_stream", stage="result", exc=exc)
        return [_line({"ok": False, "error": {
            "code": "engine_internal_error", "message": "Orchestration streaming failed.",
            "retryable": False, "metadata": None}})]


async def answer_live(service: Any, **request: Any) -> ServiceResponse | LiveAnswer:
    """Run one ordinary JSON request; a ``LiveAnswer`` as soon as there is text, else its response."""
    sink = AnswerSink()
    token = ANSWER_SINK.set(sink)
    try:
        task = asyncio.create_task(service.handle(**request))
    finally:
        ANSWER_SINK.reset(token)
    first = asyncio.ensure_future(sink.queue.get())
    try:
        await asyncio.wait({first, task}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        first.cancel()
        task.cancel()
        await asyncio.gather(first, task, return_exceptions=True)
        raise
    if first.done():
        return LiveAnswer(first.result(), sink, task)
    first.cancel()
    return LiveAnswer(sink.queue.get_nowait(), sink, task) if not sink.queue.empty() else task.result()


__all__ = [
    "ANSWER_CONTENT_TYPE", "ANSWER_SINK", "AnswerSink", "CompletionReader", "LiveAnswer", "answer_live",
    "read_step", "sink_for",
]
