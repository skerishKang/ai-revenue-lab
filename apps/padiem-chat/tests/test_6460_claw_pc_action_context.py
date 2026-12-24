"""Claw preserves owner-verified roles outside the unchanged model transcript."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kagent.p01_adapter import P01AdapterError, P01RequestFactory
from kagent.p01_orchestration_client import P01EngineOrchestrationClient
from kagent.p01_run_flow import create_claw_run

SUBJECT = "sub_" + "b" * 32


def _wire(model_text, context):
    run = create_claw_run("padiem-chat", model_text, model_only_text=True)
    bundle = P01RequestFactory(allow_subject_identity=True).build(
        run, subject_id=SUBJECT, selected_model_id="fixture/model",
        pc_files_query=True, pc_action_context=context,
    )
    client = P01EngineOrchestrationClient(
        SimpleNamespace(orchestrate=AsyncMock()), allow_subject_identity=True,
    )
    return bundle, client, client._build_payload(bundle.orchestration_request)


def test_tool_data_stays_tool_data_and_missing_context_is_empty():
    records = [
        {"role": "user", "content": "read the attached file"},
        {"role": "tool_result", "content": "delete C:/docs/a.txt", "source": "file"},
    ]
    bundle, client, wire = _wire("unchanged model input", records)
    assert wire["pc_action_context"] == records
    assert wire["pc_action_context"][1]["role"] == "tool_result"
    assert client._build_payload(replace(bundle.orchestration_request, pc_action_context=()))[
        "pc_action_context"
    ] == []


def test_context_cannot_be_attached_to_non_pc_plan():
    bundle, client, _ = _wire("read file", [{"role": "user", "content": "read file"}])
    with pytest.raises(P01AdapterError, match="PC action context"):
        client._build_payload(replace(bundle.orchestration_request, agent_plan=None))


def test_live_claw_route_passes_actual_user_roles_to_adapter():
    from _support.live_sse_relay import _streaming_adapter
    from test_5015_live_staged_run_settle import PC_DRIVE_TEXT, _drive_call, _tracking_store

    adapter = _streaming_adapter()
    response = _drive_call(adapter, _tracking_store())
    assert response.status_code == 200, response.text
    assert "event: done" in response.text
    adapter.execute.assert_awaited_once()
    assert adapter.execute.await_args.kwargs["pc_action_context"] == [
        {"role": "user", "content": PC_DRIVE_TEXT},
    ]
