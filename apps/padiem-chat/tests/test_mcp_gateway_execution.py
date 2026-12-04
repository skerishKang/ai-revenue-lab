"""The MCP adapter emits the real SDK wire after the existing owner gates."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from padiem_ai_engine_client import EngineTransportResponse, PadiemAiEngineClient

from app import mcp_gateway_execution as execution
from app.orchestration_bridge import B62EngineOrchestrationBridge


from _support.mcp_gateway_execution import (
    DEVICE,
    History,
    PRINCIPAL,
    RecordingTransport,
    UID,
    harness,
)









@pytest.mark.parametrize("tool,args", [
    ("pc_list", {"path": "."}), ("pc_search", {"query": "notes"}),
    ("pc_read", {"path": "notes.txt"}),
    ("pc_write", {"path": "notes.txt", "content": "hello"}),
    ("pc_move", {"path": "notes.txt", "destination": "new.txt"}),
    ("pc_delete", {"path": "notes.txt"}),
])
def test_actual_bridge_and_sdk_keep_server_provenance_separate(monkeypatch, tool, args):
    request, transport, history, calls = harness(monkeypatch)
    result = asyncio.run(execution.execute_mcp_pc_tool(request, PRINCIPAL, tool, args))
    assert result["status"] == "completed"
    assert len(transport.calls) == 1
    sent = json.loads(transport.calls[0]["body"])
    assert sent["app_id"] == "padiem-chat"
    assert sent["subject_id"] == "sub_" + "a" * 32
    assert sent["pc_action_context"] == []
    assert sent["messages"][0]["role"] == "assistant"
    assert sent["pc_gateway"]["source"] == "mcp"
    assert sent["pc_gateway"]["token_id"] == PRINCIPAL["token_id"]
    assert "approval_id" not in sent["pc_gateway"]
    assert all(item["device_id"] == DEVICE for item in sent["tool_arguments"].values())
    assert sent["pc_delegation"] == {"version": 1, "rules": []}
    assert [call[0] for call in calls[:3]] == ["identity", "context", "grant"]
    assert history.runs[0]["user_id"] == UID
    assert history.runs[0]["user_text"].startswith("외부 AI 도구 요청:")


def test_foreign_device_stops_before_engine_or_history(monkeypatch):
    request, transport, history, _ = harness(monkeypatch, matching=False)
    with pytest.raises(execution.ChatPCDriveError):
        asyncio.run(execution.execute_mcp_pc_tool(request, PRINCIPAL, "pc_read", {"path": "notes.txt"}))
    assert not transport.calls and not history.runs


def test_exact_store_approval_receipt_only(monkeypatch):
    from app.mcp_gateway_store import mcp_request_digest
    request, transport, _, _ = harness(monkeypatch)
    arguments = {"path": "notes.txt", "content": "hello"}
    approval = {"approval_id": "approval_fixture", "request_digest": mcp_request_digest("pc_write", arguments)}
    asyncio.run(execution.execute_mcp_pc_tool(request, PRINCIPAL, "pc_write", arguments, approval=approval))
    assert json.loads(transport.calls[-1]["body"])["pc_gateway"]["approval_id"] == "approval_fixture"
    for forged in (True, {"approved": True}, {**approval, "request_digest": "wrong"}):
        with pytest.raises(ValueError):
            asyncio.run(execution.execute_mcp_pc_tool(request, PRINCIPAL, "pc_write", arguments, approval=forged))
    assert len(transport.calls) == 1


@pytest.mark.parametrize("field", ["device_id", "owner_id", "approved", "pc_gateway", "user_intent"])
def test_client_authority_arguments_rejected(monkeypatch, field):
    request, transport, _, _ = harness(monkeypatch)
    with pytest.raises(ValueError):
        asyncio.run(execution.execute_mcp_pc_tool(request, PRINCIPAL, "pc_delete", {"path": "notes.txt", field: "fake"}))
    assert not transport.calls


@pytest.mark.parametrize("tool,arguments,expected_tool,expected_steps", [
    ("pc_write", {"path": "notes.txt", "content": "끝", "mode": "append"},
     "claw.pc.write_file", ["write_file", "move_file", "delete_file"]),
    ("pc_mkdir", {"path": "new-folder"}, "claw.pc.mkdir", ["mkdir"]),
])
def test_append_and_mkdir_keep_their_tool_plan_and_arguments(
    monkeypatch, tool, arguments, expected_tool, expected_steps,
):
    request, transport, history, _ = harness(monkeypatch)
    result = asyncio.run(execution.execute_mcp_pc_tool(request, PRINCIPAL, tool, arguments))
    assert result["status"] == "completed"
    sent = json.loads(transport.calls[0]["body"])
    assert sent["pc_gateway"]["tool_id"] == expected_tool
    assert sent["pc_gateway"]["arguments"] == arguments
    assert [step["step_id"] for step in sent["agent_plan"]["steps"]] == expected_steps
    assert history.runs[0]["action"] == "pc_files_query"


def test_an_append_approval_cannot_run_an_overwrite(monkeypatch):
    from app.mcp_gateway_store import mcp_request_digest
    request, transport, _, _ = harness(monkeypatch)
    overwrite = {"path": "notes.txt", "content": "덮어쓰기"}
    append = {**overwrite, "mode": "append"}
    stale = {
        "approval_id": "approval_overwrite",
        "request_digest": mcp_request_digest("pc_write", overwrite),
    }
    with pytest.raises(ValueError):
        asyncio.run(execution.execute_mcp_pc_tool(
            request, PRINCIPAL, "pc_write", append, approval=stale,
        ))
    assert not transport.calls


def test_an_unknown_write_mode_is_refused_before_the_engine(monkeypatch):
    request, transport, _, _ = harness(monkeypatch)
    with pytest.raises(ValueError):
        asyncio.run(execution.execute_mcp_pc_tool(
            request, PRINCIPAL, "pc_write",
            {"path": "notes.txt", "content": "x", "mode": "prepend"},
        ))
    assert not transport.calls


@pytest.mark.parametrize("selector", [
    {"offset": 0, "length": 1000},
    {"start_line": 1, "line_count": 50},
    {"page": 1, "page_count": 1},
    {"sheet": "Sheet1", "range": "A1:B2"},
])
def test_image_read_ignores_range_selectors_and_reads_the_whole_file(monkeypatch, selector):
    # The text range reader refuses picture bytes and answers with a size only,
    # so an image read keeps the whole-file tool whatever selector it carried.
    request, transport, _, _ = harness(monkeypatch)
    result = asyncio.run(execution.execute_mcp_pc_tool(
        request, PRINCIPAL, "pc_read", {"path": "shot.PNG", **selector}))
    assert result["status"] == "completed"
    gateway = json.loads(transport.calls[0]["body"])["pc_gateway"]
    assert gateway["tool_id"] == "claw.pc.read_file"
    assert gateway["arguments"] == {"path": "shot.PNG"}


def test_text_range_read_keeps_the_chunk_tool(monkeypatch):
    request, transport, _, _ = harness(monkeypatch)
    asyncio.run(execution.execute_mcp_pc_tool(
        request, PRINCIPAL, "pc_read", {"path": "notes.txt", "offset": 0, "length": 1000}))
    gateway = json.loads(transport.calls[0]["body"])["pc_gateway"]
    assert gateway["tool_id"] == "claw.pc.read_file_chunk"
    assert gateway["arguments"] == {"path": "notes.txt", "offset": 0, "length": 1000}


@pytest.mark.parametrize("path,selector,tool_id,wire", [
    ("Book.XLSX", {}, "claw.pc.read_file_chunk", {"xlsx_list": True}),
    ("Book.xlsx", {"sheet": "Sheet1", "range": "A1:B2"}, "claw.pc.read_file_chunk",
     {"sheet": "Sheet1", "range": "A1:B2"}),
    ("other.bin", {}, "claw.pc.read_file", {}),
])
def test_xlsx_metadata_routing_keeps_existing_reads(monkeypatch, path, selector, tool_id, wire):
    request, transport, _, _ = harness(monkeypatch)
    asyncio.run(execution.execute_mcp_pc_tool(request, PRINCIPAL, "pc_read", {"path": path, **selector}))
    gateway = json.loads(transport.calls[0]["body"])["pc_gateway"]
    assert gateway["tool_id"] == tool_id
    assert gateway["arguments"] == {"path": path, **wire}
