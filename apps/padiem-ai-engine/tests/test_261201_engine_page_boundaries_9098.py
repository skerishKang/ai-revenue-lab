"""#9098 Engine boundaries: physical pages resume; only members keep totals."""

from __future__ import annotations

import hashlib
import json

import pytest

from padiem_ai_core.pc_chunk_result import pc_chunk_projection
from padiem_ai_core.pc_output_cursor import InvalidOutputPage, iter_verified_output
from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS, limits_for_admin
from padiem_ai_core.tool_runtime import ToolHandlerError

from app.claw_pc_query_step_driver import _pc_search_projection

HANDLE = "a" * 64
SEARCH_CURSOR = "b" * 32


@pytest.mark.parametrize("grade", [False, None, "admin", 1])
def test_only_verified_true_selects_unbounded_output_grade(grade):
    assert limits_for_admin(grade) is MEMBER_LIMITS
    assert MEMBER_LIMITS.read_max_bytes == 20_000_000
    assert ADMIN_LIMITS.read_max_bytes is None
    assert limits_for_admin(True) is ADMIN_LIMITS


@pytest.mark.asyncio
async def test_output_transfer_crosses_multiple_pages_and_verifies_last_byte():
    content = b"n" * (PC_OUTPUT_PART_BYTES * 2 + 7)
    visited = []

    async def fetch(request):
        start = request["offset"]
        end = min(start + request["length"], len(content))
        visited.append((start, end))
        return {
            "handle": HANDLE, "offset": start, "next_offset": end,
            "bytes_returned": end - start, "committed_bytes": len(content),
            "content": content[start:end].decode("ascii"),
            "eof": end == len(content),
        }

    ref = {"handle": HANDLE, "size": len(content)}
    expected = hashlib.sha256(content).hexdigest()
    pieces = [part async for part in iter_verified_output(ref, fetch=fetch, sha256=expected)]
    assert "".join(pieces).encode("ascii") == content
    assert len(visited) == 3
    assert visited[0] == (0, PC_OUTPUT_PART_BYTES)
    assert visited[-1][1] == len(content)
    with pytest.raises(InvalidOutputPage, match="digest"):
        _ = [part async for part in iter_verified_output(ref, fetch=fetch, sha256="0" * 64)]


def test_a_megabyte_is_a_range_not_the_file_total():
    size = 1_000_001
    first = pc_chunk_projection(
        json.dumps({
            "ok": True, "unit": "bytes", "size_bytes": size,
            "offset": 0, "next_offset": 1_000_000, "eof": False,
            "text": "x" * 1_000_000, "partial": False,
        }),
        offset=0, length=1_000_000,
    )
    second = pc_chunk_projection(
        json.dumps({
            "ok": True, "unit": "bytes", "size_bytes": size,
            "offset": 1_000_000, "next_offset": size, "eof": True,
            "text": "y", "partial": False,
        }),
        offset=1_000_000, length=1_000_000,
    )
    assert first["has_more"] is True and first["next_cursor"] == 1_000_000
    assert first["source_complete"] is True
    assert second["eof"] is True and second["next_cursor"] is None
    assert first["text"][-1] + second["text"] == "xy"
    assert first["size_bytes"] == second["size_bytes"] == size


def _search_row(index):
    return {
        "path": f"page/row-{index:03}.txt",
        "size_bytes": index, "modified_utc": "2026-12-01T00:00:00Z",
        "content_state": "name_only", "line": None, "snippet": "", "reason": "",
    }


def _search_page(entries, **changes):
    fields = {
        "ok": True, "entries": entries, "count": len(entries),
        "engine": "list", "office": "none", "truncated": False,
        "scan_truncated": False, "has_more": False,
        "status": "completed", "truncation_reason": "none",
        "continuation_allowed": False,
    }
    fields.update(changes)
    return json.dumps(fields)


def test_engine_projects_fifty_plus_one_search_rows_without_a_total_cap():
    first = _pc_search_projection(
        _search_page(
            [_search_row(i) for i in range(50)],
            status="running", truncation_reason="page_full",
            has_more=True, continuation_allowed=True,
            next_cursor=SEARCH_CURSOR,
        ),
        query="needle", mode="name",
    )
    second = _pc_search_projection(
        _search_page([_search_row(50)]), query="needle", mode="name",
    )
    assert first["count"] == 50 and first["has_more"] is True
    assert first["next_cursor"] == SEARCH_CURSOR
    assert second["count"] == 1 and second["has_more"] is False
    assert second.get("next_cursor") is None
    assert [x["path"] for x in first["entries"] + second["entries"]] == [
        _search_row(i)["path"] for i in range(51)
    ]
    with pytest.raises(ToolHandlerError) as exc:
        _pc_search_projection(
            _search_page([_search_row(i) for i in range(51)]),
            query="needle", mode="name",
        )
    assert exc.value.code == "pc_search_output_invalid"
