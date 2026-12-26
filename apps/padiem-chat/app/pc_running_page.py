"""#9124 item 11 part 2: one page of a running detached PC job, read through the queue.

A read of a job that is still running asks the PC for one page of the job's output: the
queue stages a read-only page request from the job's own row, and the PC answers it with
one frame. The queue keeps that frame until this read takes it, and this module checks the
frame against the page that was asked for before any byte is returned. A page is never a
conversation message.

A job the PC helper runs itself is answered by the queue at once, from the output the helper
already reported, as the same frame: then no page request exists and the PC is not asked.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import time

from padiem_ai_core.pc_detached_page import (
    page_text, parse_detached_output_page, valid_page_request,
)

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

REFUSED_PAGE = "pc_output_page_refused"
UNAVAILABLE_PAGE = "pc_output_page_unavailable"
#: The wait between two looks at the queue for the PC's answer.
PAGE_PROBE_SECONDS = 0.25  # tier-limit-keep: 3 receiving-side poll interval for a held reply


def is_detached_shell_operation(operation) -> bool:
    """A detached shell job: the PC keeps its output in a job folder while it runs."""
    return isinstance(operation, dict) and operation.get("op") == "shell" and operation.get("detached") is True


def _page_fields(frame_base64, offset):
    """The page the frame holds, checked against the offset asked for."""
    try:
        raw = base64.b64decode(frame_base64.encode("ascii"), validate=True)
        data, committed = parse_detached_output_page(raw, offset)
        text, first, following = page_text(data, offset)
    except (UnicodeEncodeError, ValueError):
        return {"refused": REFUSED_PAGE}
    return {"output": text, "offset": first, "bytes_returned": following - first,
            "next_offset": following, "committed_bytes": committed, "eof": False}


async def read_running_job_page(history, *, user_id, job_id, offset, length, wait_seconds):
    """Return the page fields, {"running": True} when the PC has not answered in time,
    {"refused": code} for a reply that is not this page, or None when this store cannot
    stage pages (nothing was asked of the PC)."""
    create = getattr(history, "create_oracle_mesh_page_dispatch", None)
    held = getattr(history, "read_oracle_mesh_page_result", None)
    if not callable(create) or not callable(held):
        return None
    if not valid_page_request(offset, length):
        return {"refused": REFUSED_PAGE}
    try:
        dispatch_id = await create(user_id=user_id, job_id=job_id, offset=offset, length=length)
    except Exception:
        return {"refused": UNAVAILABLE_PAGE}
    deadline = time.monotonic() + wait_seconds
    if isinstance(dispatch_id, dict):
        return await _reported_job_page(create, dispatch_id, deadline, offset, dict(
            user_id=user_id, job_id=job_id, offset=offset, length=length))
    if not isinstance(dispatch_id, str) or not dispatch_id:
        return None
    while True:
        try:
            frame = await held(dispatch_id=dispatch_id)
        except Exception:
            return {"refused": UNAVAILABLE_PAGE}
        if isinstance(frame, str):
            return _page_fields(frame, offset)
        if time.monotonic() >= deadline:
            return {"running": True}
        await asyncio.sleep(PAGE_PROBE_SECONDS)


async def _reported_job_page(create, answer, deadline, offset, page):
    """The queue's own answer for a helper-run job; an offset not reached yet is asked again."""
    while isinstance(answer, dict):
        if isinstance(answer.get("frame"), str):
            return _page_fields(answer["frame"], offset)
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(PAGE_PROBE_SECONDS)
        try:
            answer = await create(**page)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="pc_running_page", stage="reported_job_page", exc=exc)
            return {"refused": UNAVAILABLE_PAGE}
    # Not reached in time, or the job ended meanwhile: the next read says which.
    return {"running": True}


async def read_reported_shell_page(history, *, user_id, job_id, offset, length):
    """Read the server's verified stdout inbox, never stage a PC exchange.

    Its bytes are the same prefix as the helper's running.bin and the final
    stdout+rendered-stderr result. An absent report or partial UTF-8 character
    is not a bad PC page; the caller can keep waiting for a committed result.
    """
    reader = getattr(history, "read_helper_shell_page", None)
    if not callable(reader):
        return None
    try:
        frame = await reader(user_id=user_id, dispatch_id=job_id, offset=offset, length=length)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_running_page", stage="read_reported_shell_page", exc=exc)
        return None
    if not isinstance(frame, str):
        return None
    page = _page_fields(frame, offset)
    return None if "refused" in page else page
