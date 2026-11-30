"""#9124 - one place decides whether a PC result is inline text or a stored-output handle.

Text up to 4096 characters stays inline; longer text and every job_output re-read become a
handle; a range page is never replaced by a handle unless the caller forces one. Fake stores
only, no import from another test, and every call has a time bound.
"""
from __future__ import annotations

import asyncio
import hashlib

import pytest
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

from app.oracle_mesh_engine_output import _engine_pc_result_body

OWNER = "usr_" + "a" * 32
CONVERSATION = "chat_" + "b" * 32
RUN = "run-inline-or-handle"
HANDLE = "1" * 64


class _History:
    def __init__(self, text):
        self.data = text.encode("utf-8")
        self.stored = []

    async def read_oracle_mesh_original(self, *, user_id, dispatch_id, conversation_id, message_id):
        return self.data, hashlib.sha256(self.data).hexdigest()

    async def store_pc_output(self, *, content, **_owner):
        self.stored.append(content)
        return {"handle": HANDLE, "size": len(content.encode("utf-8")),
                "head": content[:8], "tail": content[-8:], "truncated": True}


def _body(text, *, range_page, mode):
    history = _History(text)
    digest = hashlib.sha256(history.data).hexdigest()
    call_ref = RUN + (":read_file_chunk:1" if range_page else ":list_folder:1")
    dispatch = {"dispatch_id": "dsp_" + "c" * 32, "kind": "command", "command_id": "cmd-1",
                "revision_ref": "rev-1", "tool_request_ref": call_ref,
                "result_bytes": len(history.data), "result_sha256": digest}

    async def run():
        async with asyncio.timeout(5):
            return await _engine_pc_result_body(
                history, uid=OWNER, payload={"subject_id": "subject", "run_id": RUN},
                dispatch=dispatch, run={"conversation_id": CONVERSATION}, device_id="node//pc-a",
                mode=mode, limits=MEMBER_LIMITS)

    result, error = asyncio.run(run())
    assert error is None
    return result, history


@pytest.mark.parametrize("length, range_page, mode, handled", [
    (4096, False, "result", False),      # at the edge: still inline
    (4097, False, "result", True),       # one character over: a handle
    (4097, True, "result", False),       # a range page keeps its JSON intact
    (5, False, "job_output", True),      # a job_output re-read is always a handle
    (4097, True, "job_output", True),    # forcing wins over the range rule
])
def test_inline_or_handle_is_decided_once(length, range_page, mode, handled):
    text = "a" * length
    result, history = _body(text, range_page=range_page, mode=mode)
    assert result["content_bytes"] == length
    if handled:
        assert history.stored == [text]
        assert result["output_ref"]["handle"] == HANDLE
        assert result["output"] != text
    else:
        assert history.stored == []
        assert "output_ref" not in result
        assert result["output"] == text
