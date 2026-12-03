"""#261203: a finished byte-range read reports its own byte counts at the top of the answer.

The range answer carries the text and the file size, but the top-level bytes_returned and
committed_bytes kept the empty-read defaults (0), so a reader of the counts saw nothing read
while the output held the whole range. Counts of the other units (lines, pages, cells) are not
bytes and keep their old answer.
"""
from __future__ import annotations

import asyncio
import json

from app import mcp_pc_read_chunk_result as chunk
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

OWNER = "usr_" + "a" * 32
RUN = "chat_pcq_" + "1" * 32
REF = RUN + ":read_file_chunk:1"
JOB = "dsp_" + "c" * 32
CRLF_ANSWER = (
    '{"ok":true,"unit":"bytes","size_bytes":54,"offset":0,"length_bytes":40,"next_offset":40,'
    '"eof":false,"text":"def add(a, b):\\r\\n    return a + b\\r\\n\\r\\nprin"}\r\r\n\r\n'
)
LINES_ANSWER = ('{"ok":true,"unit":"lines","size_bytes":3,"start_line":1,"line_count":2,"text":"a\\nb",'
                '"has_more":false,"truncated":false,"source_complete":true,"eof":true,"partial":false,'
                '"truncation_reason":null,"next_cursor":null}')


def _read(monkeypatch, body, selectors):
    async def limits(request, user_id):
        return MEMBER_LIMITS

    async def original(request, **_):
        return body

    monkeypatch.setattr(chunk, "verified_pc_tool_limits", limits)
    monkeypatch.setattr(chunk, "_read_original", original)
    private = {"job_operation": {"op": "read_chunk", "selectors": selectors}, "tool_request_ref": REF,
               "run_id": RUN, "user_id": OWNER, "dispatch_id": JOB, "_mcp_start_tool": "pc_read"}
    dispatch = {"run_id": RUN, "dispatch_id": JOB, "tool_request_ref": REF, "state": "done",
                "termination": "exited", "exit_code": 0}
    return asyncio.run(asyncio.wait_for(chunk.read_chunk_job_result(
        None, identity={"user_id": OWNER}, private=private, dispatch=dispatch, run={"run_id": RUN}), 5))


def test_a_byte_range_reports_the_bytes_it_returned_and_the_file_size(monkeypatch):
    result = _read(monkeypatch, CRLF_ANSWER, {"offset": 0, "length": 40})
    assert result["status"] == "completed"
    assert json.loads(result["output"])["next_offset"] == 40
    assert (result["bytes_returned"], result["committed_bytes"]) == (40, 54)
    assert result["offset"] == 0 and result["next_offset"] == 40 and result["eof"] is False


def test_a_range_of_another_unit_keeps_its_old_answer(monkeypatch):
    result = _read(monkeypatch, LINES_ANSWER, {"start_line": 1, "line_count": 2})
    assert result["status"] == "completed"
    assert "bytes_returned" not in result and "committed_bytes" not in result
