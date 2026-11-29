"""The shell reader keeps the file tool's postcondition contract on a late result."""

import base64
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.mcp_gateway_shell import execute_pc_shell_read


@pytest.mark.asyncio
async def test_signed_write_tracks_only_immutable_append_expectations(monkeypatch):
    from _support import pc_read_dispatch as fixture
    from app.oracle_mesh_engine_files import oracle_mesh_engine_chat_files_call

    state = fixture._state(monkeypatch, links=[{
        **fixture._owner_link(fixture.NODE), "roots": [{"label": "E:", "path": "E:"}]}])
    claim = {"version": 1, "requested": "files_write", "admitted": "files_write",
             "source": "declared", "ops": ["write"], "app_id": "padiem-chat"}
    payload = fixture._base_payload(op="write", path="E:/notes.txt", content="appendix",
                                    append=True, device_id=fixture.NODE, mcp_job_result=True)
    for invalid in (1, None, False):
        response = await oracle_mesh_engine_chat_files_call(fixture._SignedRequest(
            state, {**payload, "mcp_job_result": invalid}, scope=claim))
        assert response.status_code == 400
        assert not state.history_store.rows
    response = await oracle_mesh_engine_chat_files_call(fixture._SignedRequest(state, payload, scope=claim))
    assert response.status_code == 200
    row, = state.history_store.rows.values()
    assert row["job_operation"] == {
        "op": "write", "path": "E:/notes.txt", "mode": "append",
        "expected_bytes": 8, "expected_sha256": hashlib.sha256(b"appendix").hexdigest()}
    assert row["background"] is False


@pytest.mark.parametrize("case,expected", [
    ("verified", "completed"), ("digest_mismatch", "failed"), ("refused", "failed"),
    ("no_metadata", "unavailable"), ("no_reference", "unavailable"),
    ("corrupt_original", "unavailable"), ("missing_evidence", "unavailable"),
])
@pytest.mark.asyncio
async def test_resume_edit_requires_its_disk_evidence_before_releasing_preview(case, expected):
    digest = hashlib.sha256(b"changed").hexdigest()
    account = {"op": "edit", "ok": case != "refused", "reason": "edit_not_found",
               "backup": "archive.txt", "bytes": 7, "replacement_count": 1,
               "line_start": 1, "line_end": 1, "newline_converted": False, "truncated": False,
               "before_context": "marker_before", "after_context": "marker_after",
               "edit_expected_sha256": digest, "verification": {
                   "version": 1, "status": "observed", "source_exists": True,
                   "target_exists": True, "target_is_file": True, "target_bytes": 7,
                   "target_sha256": "f" * 64 if case == "digest_mismatch" else digest,
                   "backup_exists": True, "backup_is_file": True, "edit_verified": True}}
    if case == "missing_evidence":
        account.pop("verification")
    raw = b"PADIEM_PC_ACCOUNT=" + base64.b64encode(json.dumps(account).encode())
    original_sha = hashlib.sha256(raw).hexdigest()
    uid, job, run = "owner", "dsp_" + "a" * 32, "run_origin"
    identity = {"user_id": uid, "device_id": "dev_" + "b" * 32, "token_id": "token"}
    row = {**identity, "dispatch_id": job, "run_id": run, "state": "done",
           "tool_request_ref": run + ":edit_file:" + "c" * 24, "kind": "command",
           "command_id": "command", "revision_ref": "revision", "termination": "exited",
           "exit_code": 0, "result_bytes": len(raw), "result_sha256": original_sha,
           "job_operation": {"op": "edit", "path": "notes.txt", "edit": True}}
    if case == "no_metadata":
        row.pop("job_operation")
    elif case == "no_reference":
        row.pop("tool_request_ref")
        row.pop("job_operation")
    history = SimpleNamespace(
        get_pc_output_dispatch_for_owner=AsyncMock(return_value=row),
        get_oracle_mesh_dispatch_for_owner=AsyncMock(return_value=row),
        get_claw_run=AsyncMock(return_value={"run_id": run, "conversation_id": "chat_" + "d" * 32}),
        read_oracle_mesh_original=AsyncMock(return_value=(
            raw, "0" * 64 if case == "corrupt_original" else original_sha)))
    receipts = SimpleNamespace(job_receipt_tool=AsyncMock(return_value="pc_edit"))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=history, mcp_gateway_store=receipts)))
    result = await execute_pc_shell_read(request, identity=identity, subject_id="subject",
                                        arguments={"job_id": job, "offset": 0, "length": 1024})
    assert result["status"] == expected and result["job_id"] == job
    assert result.get("output_ref") is None and "PADIEM_PC_ACCOUNT" not in str(result)
    assert ("marker_after" in result["output"]) is (case == "verified")
    if case == "refused":
        assert result["action_verification"]["reason"] == "edit_not_found"
