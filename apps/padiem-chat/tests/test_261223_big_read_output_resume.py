"""A 603,534-byte read result resumes a partial stored-output copy."""
from __future__ import annotations

import asyncio
import hashlib

from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

from app.oracle_mesh_engine_output import _engine_pc_result_body

OWNER = "usr_" + "a" * 32
CONVERSATION = "chat_" + "b" * 32
RUN = "run-big-read"
HANDLE = "1" * 64
SIZE = 603_534


class _History:
    def __init__(self, text):
        self.data = text.encode("utf-8")
        self.store_calls = []

    async def read_oracle_mesh_original(self, *, user_id, dispatch_id, conversation_id, message_id):
        return self.data, hashlib.sha256(self.data).hexdigest()

    async def store_pc_output(self, *, content, **_owner):
        self.store_calls.append(len(content.encode("utf-8")))
        if len(self.store_calls) == 1:
            return {"pending": True, "offset": 524_288, "size": SIZE}
        return {"handle": HANDLE, "size": SIZE, "head": content[:8],
                "tail": content[-8:], "truncated": True}


def test_a_six_hundred_thousand_byte_read_resumes_a_pending_output_copy():
    text = "x" * SIZE
    history = _History(text)
    digest = hashlib.sha256(history.data).hexdigest()
    dispatch = {
        "dispatch_id": "dsp_" + "c" * 32, "kind": "read", "command_id": "cmd-1",
        "revision_ref": "rev-1", "tool_request_ref": RUN + ":read_file:1",
        "result_bytes": SIZE, "result_sha256": digest,
    }

    async def run():
        async with asyncio.timeout(5):
            return await _engine_pc_result_body(
                history, uid=OWNER, payload={"subject_id": "subject", "run_id": RUN},
                dispatch=dispatch, run={"conversation_id": CONVERSATION},
                device_id="node//pc-a", mode="result", limits=MEMBER_LIMITS,
            )

    result, error = asyncio.run(run())
    assert error is None
    assert result["output_ref"]["handle"] == HANDLE
    assert result["content_bytes"] == SIZE
    assert len(history.store_calls) == 2
    assert history.store_calls == [SIZE, SIZE]


class _FailingHistory(_History):
    async def store_pc_output(self, *, content, **_owner):
        self.store_calls.append(len(content.encode("utf-8")))
        if len(self.store_calls) == 1:
            raise RuntimeError("queue call timed out")
        return {"handle": HANDLE, "size": SIZE, "head": content[:8],
                "tail": content[-8:], "truncated": True}


def test_a_store_error_is_not_hidden_by_a_retry():
    text = "y" * SIZE
    history = _FailingHistory(text)
    digest = hashlib.sha256(history.data).hexdigest()
    dispatch = {
        "dispatch_id": "dsp_" + "d" * 32, "kind": "read", "command_id": "cmd-2",
        "revision_ref": "rev-2", "tool_request_ref": RUN + ":read_file:2",
        "result_bytes": SIZE, "result_sha256": digest,
    }

    async def run():
        async with asyncio.timeout(5):
            return await _engine_pc_result_body(
                history, uid=OWNER, payload={"subject_id": "subject", "run_id": RUN},
                dispatch=dispatch, run={"conversation_id": CONVERSATION},
                device_id="node//pc-a", mode="result", limits=MEMBER_LIMITS,
            )

    result, error = asyncio.run(run())
    assert result is None and error.status_code == 503
    assert history.store_calls == [SIZE]


class _StuckHistory(_History):
    async def store_pc_output(self, *, content, **_owner):
        self.store_calls.append(len(content.encode("utf-8")))
        return {"pending": True, "offset": 524_288, "size": SIZE}


def test_a_pending_copy_that_does_not_advance_is_reported_missing():
    history = _StuckHistory("z" * SIZE)
    digest = hashlib.sha256(history.data).hexdigest()
    dispatch = {
        "dispatch_id": "dsp_" + "e" * 32, "kind": "read", "command_id": "cmd-3",
        "revision_ref": "rev-3", "tool_request_ref": RUN + ":read_file:3",
        "result_bytes": SIZE, "result_sha256": digest,
    }

    async def run():
        async with asyncio.timeout(5):
            return await _engine_pc_result_body(
                history, uid=OWNER, payload={"subject_id": "subject", "run_id": RUN},
                dispatch=dispatch, run={"conversation_id": CONVERSATION},
                device_id="node//pc-a", mode="result", limits=MEMBER_LIMITS,
            )

    result, error = asyncio.run(run())
    assert result is None and error.status_code == 503
    assert len(history.store_calls) == 2
