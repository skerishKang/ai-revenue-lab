"""#9124 - a stored output is read by its cursor without touching the PC's dispatch lane.

A page read goes Chat's output route -> the queue's PcOutputStore -> a file. The core cursor is
driven through the real route function and the real store, over a history object that records any
attempt to reach the dispatch lane. Every wait has a bound; no import from another test.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
import sys

QUEUE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(QUEUE_ROOT))

from pc_output_store import PcOutputStore  # noqa: E402
from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES  # noqa: E402
from padiem_ai_core.pc_output_cursor import iter_verified_output  # noqa: E402

from app.oracle_mesh_engine_output import _engine_pc_output_call  # noqa: E402

OWNER = dict(user_id="usr_" + "a" * 32, subject_id="subject", run_id="run-cursor", device_id="node//pc-a")


class _OutputRouteHistory:
    """The one door the output route may use; any other name is a touch on the dispatch lane."""

    def __init__(self, outputs):
        self._outputs = outputs
        self.touched = []

    async def read_pc_output(self, **kwargs):
        return await self._outputs.read_pc_output(**kwargs)

    def __getattr__(self, name):
        self.touched.append(name)
        raise AttributeError(name)


def test_the_output_cursor_reads_every_page_without_touching_the_dispatch_lane(tmp_path):
    text = "가" * 30_000 + "😀" + "line\n" * 40_000  # several pages, multibyte characters at page edges
    data = text.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    assert len(data) > 3 * PC_OUTPUT_PART_BYTES

    async def scenario():
        outputs = PcOutputStore(tmp_path)
        begun = await outputs.begin_pc_output(**OWNER, source="job", size=len(data), sha256=digest)
        for offset in range(0, len(data), PC_OUTPUT_PART_BYTES):
            part = data[offset:offset + PC_OUTPUT_PART_BYTES]
            await outputs.append_pc_output(
                **OWNER, upload_id=begun["upload_id"], offset=offset,
                data=base64.b64encode(part).decode("ascii"))
        ref = await outputs.finish_pc_output(**OWNER, upload_id=begun["upload_id"])
        history = _OutputRouteHistory(outputs)

        async def fetch(page):
            payload = {"mode": "read_output", "subject_id": OWNER["subject_id"],
                       "run_id": OWNER["run_id"], "handle": ref["handle"], **page}
            response = await asyncio.wait_for(_engine_pc_output_call(
                history, payload=payload, uid=OWNER["user_id"], device_id=OWNER["device_id"]), 5)
            assert response.status_code == 200
            return json.loads(response.body)["result"]

        pages = []

        async def consume():
            async for page in iter_verified_output(ref, fetch=fetch, sha256=digest):
                pages.append(page)

        await asyncio.wait_for(consume(), 30)
        return pages, history

    pages, history = asyncio.run(asyncio.wait_for(scenario(), 60))
    assert "".join(pages) == text
    assert len(pages) >= 4
    assert history.touched == []
