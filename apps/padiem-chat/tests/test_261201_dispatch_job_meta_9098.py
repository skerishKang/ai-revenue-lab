"""#9098: the D1 store stages and returns job-tracked dispatch metadata.

The D1 `create_oracle_mesh_dispatch` used to reject the `background`/
`job_operation` keywords the dispatch layer forwards for a verified admin's
job-tracked read; the resulting TypeError was swallowed as 503
`oracle_mesh_dispatch_unavailable`. These guards pin the repair:

* a job-tracked read stages its operation and reads it back by dispatch id;
* a plain member read keeps no job operation;
* a background job keeps its background flag;
* removing the keyword support (the old behaviour) fails the first guard.
"""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from _support.mesh_dispatch import (
    CONVERSATION, OWNER, RUN, _dispatch_kwargs, fixture,
)

MIGRATION_146 = (
    Path(__file__).resolve().parents[1] / "migrations" / "146_dispatch_job_meta.sql"
)
WORKSPACE = "ws-1"

JOB_OPERATION = {
    "op": "read_chunk",
    "path": "sample.pdf",
    "selectors": {"page": 1, "page_count": 23},
}


def _store(tmp_path):
    store, _bucket = fixture(tmp_path)
    # The shared fixture's fixed migration list predates 146; apply it here.
    connection = sqlite3.connect(tmp_path / "d1.sqlite3")
    try:
        connection.executescript(MIGRATION_146.read_text(encoding="utf-8"))
        connection.commit()
    finally:
        connection.close()
    asyncio.run(store.record_claw_run(
        user_id=OWNER, run_id=RUN, channel="web", action="txt_read",
        title="Claw: job meta", status="pending",
        conversation_id=CONVERSATION, workspace_id=WORKSPACE,
    ))
    return store


def test_job_tracked_read_stages_operation_and_reads_back(tmp_path):
    store = _store(tmp_path)
    row = asyncio.run(store.create_oracle_mesh_dispatch(**_dispatch_kwargs(
        kind="command", command_text="hostname.exe", read_only=True,
        job_operation=JOB_OPERATION,
    )))
    dispatch_id = row["dispatch_id"]
    assert isinstance(dispatch_id, str) and dispatch_id
    token = asyncio.run(store.get_pc_output_dispatch_for_owner(
        user_id=OWNER, dispatch_id=dispatch_id,
    ))
    assert token is not None
    assert token["dispatch_id"] == dispatch_id
    assert token["job_operation"] == JOB_OPERATION
    assert token["background"] is False


def test_plain_read_keeps_no_job_operation(tmp_path):
    store = _store(tmp_path)
    row = asyncio.run(store.create_oracle_mesh_dispatch(**_dispatch_kwargs(
        kind="command", command_text="hostname.exe", read_only=True,
    )))
    token = asyncio.run(store.get_pc_output_dispatch_for_owner(
        user_id=OWNER, dispatch_id=row["dispatch_id"],
    ))
    assert token is not None
    assert token["job_operation"] is None
    assert token["background"] is False


def test_background_job_keeps_its_flag(tmp_path):
    store = _store(tmp_path)
    row = asyncio.run(store.create_oracle_mesh_dispatch(**_dispatch_kwargs(
        kind="command", command_text="hostname.exe",
        background=True, job_operation={"op": "shell", "detached": False},
    )))
    token = asyncio.run(store.get_pc_output_dispatch_for_owner(
        user_id=OWNER, dispatch_id=row["dispatch_id"],
    ))
    assert token is not None
    assert token["background"] is True
    assert token["job_operation"] == {"op": "shell", "detached": False}
