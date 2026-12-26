"""The Engine reads the original by the queue's verified UTF-8 cursor."""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import aclosing

import pytest
from padiem_ai_core.output_store import OutputStore, PC_OUTPUT_PART_BYTES
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
from padiem_ai_core.tool_runtime import ToolHandlerError

from app import claw_pc_query_step_driver as driver
from app import pc_file_result
from app.pc_output_pages import pc_output_pages

SIZE = 8_000_001
HANDLE = "1" * 64
OWNER = "test-output-owner"


def _prepare_output(tmp_path):
    first_row = '{"Name":"'.encode()
    lead = b"[" + b" " * (PC_OUTPUT_PART_BYTES - len(first_row) - 2) + first_row
    middle = '한글😀","Length":12},'.encode()
    tail = b'{"Name":"last.txt","Length":34}]'
    fill = SIZE - len(lead) - len(middle) - len(tail)
    staged = tmp_path / "original.part"
    digest = hashlib.sha256()
    with staged.open("wb") as stream:
        def write(part):
            stream.write(part)
            digest.update(part)

        write(lead)
        write(middle)
        block = b" " * PC_OUTPUT_PART_BYTES
        for _ in range(fill // len(block)):
            write(block)
        write(block[:fill % len(block)])
        write(tail)
    store = OutputStore(tmp_path / "output")
    ref = store.commit_staged(staged, handle=HANDLE, owner=OWNER, source="test",
                              size=SIZE, sha256=digest.hexdigest())
    assert ref["size"] == SIZE
    return store, {"output": "preview", "output_ref": ref, "content_sha256": digest.hexdigest(),
                   "read_unbounded": True}


async def test_8000001_bytes_reconstruct_from_the_same_output_handle(tmp_path, monkeypatch):
    store, final = _prepare_output(tmp_path)
    offsets = []

    async def fetch(payload):
        page = store.read_page(**payload, owner=OWNER)
        offsets.append((page["offset"], page["next_offset"], page["eof"]))
        return {"result": page}

    async with asyncio.timeout(15):
        restored = tmp_path / "restored"
        with restored.open("wb") as sink:
            async with aclosing(pc_output_pages(final, fetch=fetch, code="pc_list")) as pages:
                async for text in pages:
                    sink.write(text.encode("utf-8"))
        with restored.open("rb") as source:
            assert hashlib.file_digest(source, "sha256").hexdigest() == final["content_sha256"]
        assert restored.stat().st_size == SIZE
        assert offsets[0] == (0, PC_OUTPUT_PART_BYTES - 1, False)
        assert offsets[-1][1:] == (SIZE, True)
        offsets.clear()

        async def signed_call(**kwargs):
            assert kwargs["mode"] == "read_output"
            return await fetch(kwargs["payload"])

        monkeypatch.setattr(pc_file_result, "_signed_files_call", signed_call)
        result = await driver._pc_structured_output(
            final=final, service=None, request_factory=None, secret=None, owner=None, code="pc_list")
        assert [row["Name"] for row in result] == ["한글😀", "last.txt"]
        assert offsets[-1][1:] == (SIZE, True)


async def test_member_grade_bound_is_checked_before_a_page_is_requested():
    assert MEMBER_LIMITS.read_max_bytes is not None

    async def fetch(_payload):
        pytest.fail("A member result above the grade limit must not request a page")

    final = {"output_ref": {"handle": HANDLE, "size": MEMBER_LIMITS.read_max_bytes + 1}}
    async with asyncio.timeout(2):
        with pytest.raises(ToolHandlerError, match="member limit"):
            await anext(pc_output_pages(final, fetch=fetch, code="pc_list"))


@pytest.mark.parametrize("updates", [
    {"next_offset": 0}, {"bytes_returned": 1}, {"eof": False}, {"committed_bytes": 3},
])
async def test_bad_cursor_stops_instead_of_fetching_another_page(updates):
    calls = 0

    async def fetch(_payload):
        nonlocal calls
        calls += 1
        return {"result": {"offset": 0, "bytes_returned": 2, "next_offset": 2,
                           "committed_bytes": 2, "eof": True, "content": "[]", **updates}}

    async with asyncio.timeout(2):
        with pytest.raises(ToolHandlerError, match="unavailable"):
            await anext(pc_output_pages({"output_ref": {"handle": HANDLE, "size": 2}},
                                       fetch=fetch, code="pc_list"))
    assert calls == 1


async def test_structured_reader_handles_json_tokens_split_between_pages():
    value = {"items": [{"Name": 'Escape\"😀', "Length": 10000, "nested": {"ratio": 12.5e-16}}],
             "offset": 123456, "total": 123457, "has_more": False}
    encoded = json.dumps(value, ensure_ascii=False)

    async def characters():
        for char in encoded:
            yield char

    from app.pc_output_pages import read_pc_json

    async with asyncio.timeout(2):
        assert await read_pc_json(characters()) == value


async def test_administrator_reads_past_the_member_bound_to_the_end():
    """The member bound is the grade table's; a verified administrator has none of ours."""
    size = MEMBER_LIMITS.read_max_bytes + 1
    ends = []

    async def fetch(payload):
        length = min(payload["length"], size - payload["offset"])
        end = payload["offset"] + length
        ends.append(end)
        return {"result": {"handle": payload["handle"], "content": "a" * length,
                           "offset": payload["offset"], "bytes_returned": length,
                           "next_offset": end, "committed_bytes": size, "eof": end == size}}

    final = {"output_ref": {"handle": HANDLE, "size": size}, "read_unbounded": True}
    total = 0
    async with asyncio.timeout(30):
        async for text in pc_output_pages(final, fetch=fetch, code="pc_list"):
            total += len(text)
    assert total == size and ends[-1] == size


@pytest.mark.parametrize("encoded", [
    '{"ratio": 1.25e-15, "ok": true}', "[12.5, 3]", "[1.5e+3]", '{"total": 123457.0}',
])
async def test_a_number_split_inside_its_digits_is_read_whole(encoded):
    """Top-level numbers are not decoded with their row: a page edge may cut one mid-token."""
    from app.pc_output_pages import read_pc_json

    async def characters():
        for char in encoded:
            yield char

    async with asyncio.timeout(2):
        assert await read_pc_json(characters()) == json.loads(encoded)
