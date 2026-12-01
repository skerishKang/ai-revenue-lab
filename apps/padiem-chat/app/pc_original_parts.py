"""Read the original backing a PC output handle in bounded parts."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator

from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES

from .history_errors import HistoryError


async def iter_pc_original_parts(bucket, key: str, offset: int) -> AsyncIterator[bytes]:
    read_parts = getattr(bucket, "iter_object_parts", None)
    if callable(read_parts):
        async for chunk in read_parts(key, offset, PC_OUTPUT_PART_BYTES):
            yield chunk
        return
    obj = bucket.get(key)
    if inspect.isawaitable(obj):
        obj = await obj
    body = getattr(obj, "body", None)
    if body is None or not callable(getattr(body, "getReader", None)):
        raise HistoryError("PC original stream is unavailable")
    reader = body.getReader()
    try:
        while True:
            result = await reader.read()
            if result.done:
                break
            value = result.value
            # Uint8Array subarray avoids converting a large R2 transport chunk
            # into a second, equally large Python bytes object.
            if offset >= value.length:
                offset -= value.length
                continue
            for start in range(offset, value.length, PC_OUTPUT_PART_BYTES):
                yield value.subarray(start, start + PC_OUTPUT_PART_BYTES).to_bytes()
            offset = 0
    finally:
        reader.releaseLock()
