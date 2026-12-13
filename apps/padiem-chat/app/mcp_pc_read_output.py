"""Ops issue 102: a finished whole-file read answers inside one MCP reply window.

The Engine answers a large read with its head and a stored handle (output_ref). The
handle is made by copying the verified original into the queue's output store, one
part per queue call, while the Engine's call to Chat waits. A part costs a durable
write, so 8,640,000 bytes took 74-78 s on 12-03: past the Engine's 60 s call and the
connector's own 60 s wait, so the lookup was lost both times.

The copy resumes from the offset the queue has committed, under a handle fixed by
source, dispatch id and sha256; the default "pc_tool" source used here is the one
the Engine's result body uses. So a lookup carries the copy only as far as one reply
window allows and says how far it got, and the Engine is asked once the copy is
complete, which it then finds at once. pc_shell_read pages through the same copy by
byte range, so the whole file can be read to its end, one MCP-sized reply at a time (see _stored_output_page).
"""
from __future__ import annotations

import inspect
import time

from .mcp_gateway_shell import (
    PC_OUTPUT_STAGING, PC_SHELL_READ_LONG_POLL_SECONDS, _OUTPUT_HANDLE, _dispatch_row,
    _read_original, _stored_output_page,
)
from .oracle_mesh_engine_output import PC_IMAGE_ENVELOPE_PREFIX

_NOW = time.monotonic


async def stage_read_output(request, *, uid, subject_id, device_id, dispatch_id, dispatch=None):
    """Carry the stored copy of one finished large read as far as this reply allows.

    None: nothing for this step (not a finished read, small enough for the Engine to
    answer inline, a picture, or a store that cannot resume); the caller goes on as
    before. ``{"output_ref": ...}``: the copy is complete. Otherwise a running answer
    that says how many bytes are stored; the next lookup continues from there.
    """
    store = getattr(request.app.state, "history_store", None)
    writer = getattr(store, "store_pc_output", None)
    if not callable(writer) or "stop_when" not in inspect.signature(writer).parameters:
        return None
    if dispatch is None:
        dispatch = await _dispatch_row(request, uid=uid, dispatch_id=dispatch_id)
    if not isinstance(dispatch, dict) or dispatch.get("kind") != "read" or dispatch.get("state") != "done":
        return None
    size = dispatch.get("result_bytes")
    # The Engine answers up to 4096 characters inline (_engine_pc_public_output).
    if type(size) is not int or size <= 4096:
        return None
    run = await _run_row(store, uid, dispatch.get("run_id"))
    text = None if run is None else await _read_original(request, uid=uid, dispatch=dispatch, run_row=run)
    if text is None or len(text) <= 4096:
        return None
    image_flag = dispatch.get("content_is_image")
    if image_flag is True or (image_flag is not False and text.startswith(PC_IMAGE_ENVELOPE_PREFIX)):
        return None
    stop_at = _NOW() + PC_SHELL_READ_LONG_POLL_SECONDS
    try:
        stored = await writer(user_id=uid, subject_id=subject_id, run_id=dispatch["run_id"],
                              device_id=device_id, dispatch_id=dispatch_id, content=text,
                              stop_when=lambda: _NOW() >= stop_at)
    except Exception:
        # The Engine's own copy then reports the store failure as it always has.
        return None
    if isinstance(stored, dict) and stored.get("pending") is True and type(stored.get("offset")) is int:
        staged = stored["offset"]
        return {"status": "running", "code": PC_OUTPUT_STAGING, "job_id": dispatch_id,
                "staged_bytes": staged, "content_bytes": size,
                "answer": (f"PC에서 파일을 다 읽었고, 결과 {size:,}바이트를 보관소로 옮기는 중입니다"
                           f"(지금 {staged:,}바이트). 같은 job_id로 다시 읽으면 이어서 옮깁니다.")}
    if (isinstance(stored, dict) and _OUTPUT_HANDLE.fullmatch(str(stored.get("handle", "")))
            and type(stored.get("size")) is int):
        return {"output_ref": {"handle": stored["handle"], "size": stored["size"],
                               "truncated": stored.get("truncated") is True}}
    return None


async def stored_read_page(request, *, identity, subject_id, private, dispatch, result, offset, length):
    """pc_shell_read on a finished large read: one byte page of its stored copy, or None."""
    staged = await stage_read_output(
        request, uid=identity["user_id"], subject_id=subject_id, device_id=private["device_id"],
        dispatch_id=result["job_id"], dispatch=dispatch)
    if staged is None:
        return None
    if "output_ref" not in staged:
        return {**result, **staged}
    return await _stored_output_page(
        request, identity=identity, subject_id=subject_id, dispatch=dispatch, private=private,
        result=result, ref=staged["output_ref"], offset=offset, length=length)


def read_continuation(output) -> str:
    """The line a cut pc_read preview carries: which tool reads the rest, and how."""
    job = output.get("dispatch_id") if isinstance(output, dict) else None
    named = f"job_id({job})" if isinstance(job, str) else "같은 job_id"
    return (f"앞부분과 끝부분만 담았습니다. 나머지는 pc_shell_read에 {named}와 offset(0부터)·length를 넣고, "
            "응답의 next_offset을 다음 offset으로 넣어 eof가 참이 될 때까지 이어 읽으세요.")


async def _run_row(store, uid, run_id):
    reader = getattr(store, "get_claw_run", None)
    if not callable(reader) or not isinstance(run_id, str) or not run_id:
        return None
    try:
        run = await reader(uid, run_id)
    except Exception:
        return None
    return run if isinstance(run, dict) else None
