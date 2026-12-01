"""Sequential UTF-8 transfer from a verified PC output reference."""

from __future__ import annotations

import hashlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping

from .output_store import PC_OUTPUT_PART_BYTES

_HANDLE = re.compile(r"[0-9a-f]{64}")


class InvalidOutputPage(ValueError):
    pass


async def iter_verified_output(
    ref: Mapping, *, fetch: Callable[[dict], Awaitable[dict]], sha256: str | None,
) -> AsyncIterator[str]:
    if (
        not isinstance(ref, Mapping) or not isinstance(ref.get("handle"), str)
        or not _HANDLE.fullmatch(ref["handle"])
        or type(ref.get("size")) is not int or ref["size"] < 0
    ):
        raise InvalidOutputPage("Invalid output reference")
    size = ref["size"]
    offset = 0
    digest = hashlib.sha256()
    while offset < size:
        length = min(PC_OUTPUT_PART_BYTES, size - offset)
        page = await fetch({"handle": ref["handle"], "offset": offset, "length": length})
        if not isinstance(page, dict):
            raise InvalidOutputPage("Output page is unavailable")
        value = page.get("content")
        try:
            data = value.encode("utf-8") if isinstance(value, str) else b""
        except UnicodeError as exc:
            raise InvalidOutputPage("Invalid UTF-8 output page") from exc
        end = page.get("next_offset")
        if (
            any(type(page.get(field)) is not int for field in (
                "offset", "bytes_returned", "next_offset", "committed_bytes",
            ))
            or page["offset"] != offset or page["committed_bytes"] != size
            or not data or len(data) != page["bytes_returned"]
            or end != offset + len(data) or end > offset + length
            or page.get("eof") is not (end == size)
            or page.get("handle", ref["handle"]) != ref["handle"]
        ):
            raise InvalidOutputPage("Invalid output cursor")
        offset = end
        digest.update(data)
        yield value
    if sha256 is not None and digest.hexdigest() != sha256:
        raise InvalidOutputPage("Invalid output digest")
