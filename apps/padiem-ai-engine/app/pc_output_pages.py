"""Consume a verified PC output handle without retaining its JSON transcript."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping

from padiem_ai_core.pc_output_cursor import InvalidOutputPage, iter_verified_output
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

from padiem_ai_core.tool_runtime import ToolHandlerError

_JSON_SPACE = " \t\r\n"


async def pc_output_pages(
    final: Mapping, *, fetch: Callable[[dict], Awaitable[dict]], code: str,
) -> AsyncIterator[str]:
    output = final.get("output")
    ref = final.get("output_ref")
    if ref is None:
        if not isinstance(output, str):
            raise ToolHandlerError(code + "_output_missing", "Verified PC output is unavailable")
        yield output
        return
    # Member's total result limit comes from the grade table; only the server-verified
    # read_unbounded receipt can select the administrator path. No page length is a total cap.
    bound = MEMBER_LIMITS.read_max_bytes
    if (final.get("read_unbounded") is not True and bound is not None and isinstance(ref, dict)
            and type(ref.get("size")) is int and ref["size"] > bound):
        raise ToolHandlerError(code + "_output_unavailable", "Verified PC output exceeds the member limit")

    async def fetch_page(payload):
        reply = await fetch(payload)
        return reply.get("result") if isinstance(reply, dict) else None

    try:
        async for page in iter_verified_output(ref, fetch=fetch_page, sha256=final.get("content_sha256")):
            yield page
    except InvalidOutputPage as exc:
        raise ToolHandlerError(code + "_output_unavailable", "Verified PC output is unavailable") from exc


class _JsonPages:
    """Frame top-level fields and array rows for the standard JSON decoder."""

    def __init__(self, pages: AsyncIterator[str]):
        self.pages = pages
        self.buffer = ""
        self.exhausted = False
        self.decoder = json.JSONDecoder()

    async def fill(self) -> bool:
        page = await anext(self.pages, None)
        if page is None:
            self.exhausted = True
            return False
        self.buffer += page
        return True

    async def peek(self) -> str:
        while True:
            self.buffer = self.buffer.lstrip(_JSON_SPACE)
            if self.buffer or self.exhausted:
                return self.buffer[0] if self.buffer else ""
            await self.fill()

    async def take(self, char: str) -> None:
        if await self.peek() != char:
            raise ValueError("Invalid PC JSON delimiter")
        self.buffer = self.buffer[1:]

    async def value(self):
        await self.peek()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer)
            except json.JSONDecodeError:
                if not await self.fill():
                    raise
                continue
            # A number may still have digits or an exponent on the next page.
            if end == len(self.buffer) and await self.fill():
                continue
            following = self.buffer[end] if end < len(self.buffer) else ""
            if following not in ("", ",", "]", "}", ":", *_JSON_SPACE):
                if not self.exhausted and isinstance(value, (int, float)) and following in ".eE":
                    await self.fill()
                    continue
                raise ValueError("Invalid PC JSON value")
            self.buffer = self.buffer[end:]
            return value

    async def array(self) -> list:
        await self.take("[")
        values = []
        if await self.peek() != "]":
            while True:
                values.append(await self.value())
                if await self.peek() != ",":
                    break
                await self.take(",")
        await self.take("]")
        return values

    async def object(self) -> dict:
        await self.take("{")
        values = {}
        if await self.peek() != "}":
            while True:
                key = await self.value()
                if not isinstance(key, str):
                    raise ValueError("Invalid PC JSON object key")
                await self.take(":")
                values[key] = await self.array() if await self.peek() == "[" else await self.value()
                if await self.peek() != ",":
                    break
                await self.take(",")
        await self.take("}")
        return values


async def read_pc_json(pages: AsyncIterator[str]):
    reader = _JsonPages(pages)
    start = await reader.peek()
    if start == "{":
        result = await reader.object()
    elif start == "[":
        result = await reader.array()
    else:
        result = await reader.value()
    if await reader.peek():
        raise ValueError("Unexpected text after PC JSON")
    return result
