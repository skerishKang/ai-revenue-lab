"""Late read-only job results retain the original search and range selection."""
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.mcp_gateway_shell import execute_pc_shell_read
from app.oracle_mesh_engine_files import oracle_mesh_engine_chat_files_call


@pytest.mark.asyncio
@pytest.mark.parametrize(("op", "query"), [("list", "a" * 201), ("search", "needle")])
async def test_signed_search_preserves_its_folder_and_filter(monkeypatch, op, query):
    from _support import pc_read_dispatch as fixture

    state = fixture._state(monkeypatch, links=[{
        **fixture._owner_link(fixture.NODE), "roots": [{"label": "E:", "path": "E:"}]}])
    scope, ops = ("files_list", ["list"]) if op == "list" else ("files_search", ["search_name"])
    claim = {"version": 1, "requested": scope, "admitted": scope,
             "source": "declared", "ops": ops, "app_id": "padiem-chat"}
    extra = {"mcp_search_query": query} if op == "list" else {"query": query, "search_mode": "name"}
    payload = fixture._base_payload(op=op, path="E:/sample", device_id=fixture.NODE,
                                    mcp_job_result=True, **extra)
    response = await oracle_mesh_engine_chat_files_call(fixture._SignedRequest(state, payload, scope=claim))
    assert response.status_code == 200, response.body
    row, = state.history_store.rows.values()
    assert row["job_operation"] == {"op": op, "path": "E:/sample", "search_query": query}
    assert row["background"] is False
    status_payload = {"mode": "command_status", "subject_id": fixture.SUBJECT,
                      "run_id": fixture.RUN, "dispatch_id": row["dispatch_id"]}
    status = await oracle_mesh_engine_chat_files_call(
        fixture._SignedRequest(state, status_payload, scope=claim))
    assert status.status_code == 200
    if op == "list":
        listing = json.loads(status.body)["dispatch"]
        assert listing["file_path"] == "E:/sample" and listing["list_drive_verified"] is True
    assert "search_query" not in status.body.decode()


@pytest.mark.parametrize("case", ["valid", "wrong_offset", "no_metadata", "mixed_selectors",
                                   "broken_digest", "missing_ref"])
@pytest.mark.asyncio
async def test_late_chunk_reads_verified_range_only(case):
    job, run = "dsp_" + "a" * 32, "run_sample"
    identity = {"user_id": "owner", "device_id": "dev_" + "b" * 32, "token_id": "sample"}
    original = {"ok": True, "text": "cd", "unit": "bytes", "size_bytes": 6,
                "offset": 2, "next_offset": 4, "eof": False, "internal_marker": "unprojected"}
    raw = json.dumps(original).encode()
    digest = hashlib.sha256(raw).hexdigest()
    selectors = {"offset": 0 if case == "wrong_offset" else 2, "length": 2}
    if case == "mixed_selectors":
        selectors["start_line"] = 1
    row = {**identity, "dispatch_id": job, "run_id": run, "state": "done", "kind": "command",
           "tool_request_ref": run + ":read_file_chunk:" + "c" * 24,
           "command_id": "command", "revision_ref": "revision", "termination": "exited",
           "exit_code": 0, "result_bytes": len(raw), "result_sha256": digest,
           "job_operation": {"op": "read_chunk", "path": "sample.txt", "selectors": selectors}}
    if case == "no_metadata":
        row.pop("job_operation")
    if case == "missing_ref":
        row.pop("tool_request_ref")
    history = SimpleNamespace(
        get_pc_output_dispatch_for_owner=AsyncMock(return_value=row),
        get_oracle_mesh_dispatch_for_owner=AsyncMock(return_value=row),
        get_claw_run=AsyncMock(return_value={"run_id": run, "conversation_id": "chat_" + "d" * 32}),
        read_oracle_mesh_original=AsyncMock(return_value=(raw, "0" * 64 if case == "broken_digest" else digest)))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=history, mcp_gateway_store=SimpleNamespace(job_receipt_tool=AsyncMock(return_value="pc_read")))))
    result = await execute_pc_shell_read(request, identity=identity, subject_id="subject",
                                        arguments={"job_id": job})
    assert result["job_id"] == job
    assert "unprojected" not in str(result) and result.get("output_ref") is None
    if case == "valid":
        assert result["status"] == "completed" and result["next_offset"] == 4 and result["has_more"]
        assert json.loads(result["output"])["text"] == "cd"
    else:
        assert result["status"] == "unavailable" and result["output"] == ""
