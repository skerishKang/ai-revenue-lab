"""A resumed folder search keeps its original drive, filter and row projection."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import claw_pc_query_step_driver as driver
from app.pc_gateway_action import PcGatewayAction


@pytest.mark.parametrize("admin", [True, False])
@pytest.mark.asyncio
async def test_search_metadata_and_filtered_drive_paths_survive_continuation(admin, monkeypatch):
    job, run, tool = "dsp_" + "a" * 32, "run_sample", "claw.pc.list_files"
    owner = ("subject", run, "padiem-chat", "device")
    row = {"dispatch_id": job, "run_id": run, "kind": "command"}
    result = json.dumps([{"Name": "Wanted.txt", "hidden_field": "unprojected"}, {"Name": "other.txt"}])
    staged, modes = [], []

    async def fetch(request):
        body = json.loads(request["body"])
        mode = body["mode"]
        modes.append(mode)
        if mode == "dispatch":
            staged.append(body)
            answer = {"dispatch": row}
        elif mode == "command_status":
            answer = {"dispatch": {**row, "state": "done", "file_path": "E:/sample", "list_drive_verified": True}}
        elif mode == "result":
            answer = {"dispatch": {**row, "termination": "exited", "exit_code": 0, "output": result,
                                   "content_bytes": len(result.encode()), "result_sha256": "c" * 64}}
        else:
            assert mode == "context"
            answer = {"roots": [{"label": "E:"}], "delegation_roots": [{"label": "E:", "path": "E:"}]}
        return SimpleNamespace(status=200, text=AsyncMock(return_value=json.dumps({"ok": True, **answer})))

    options = {"service": SimpleNamespace(fetch=fetch), "secret": "s" * 32,
               "request_factory": lambda _url, **kwargs: SimpleNamespace(js_object=kwargs)}
    selector = driver.ActionGuardedPCQueryStepDriver(select_step=lambda **_: None)
    gateway = {"version": 1, "source": "mcp", "request_id": "request", "token_id": "sample",
               "arguments": {"path": "E:/sample"}, "tool_id": tool, "search_query": "want",
               "unbounded_wait": admin}
    selector.configure_gateway(gateway)
    scope = driver.PC_QUERY_RUN_SCOPE.set(selector.scope_state)
    selected = driver._PC_QUERY_OWNER.set(owner)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    try:
        await driver._signed_files_call(owner=owner, mode="dispatch",
                                        payload={"op": "list", "path": "E:/sample"}, **options)
        assert staged[0]["mcp_job_result"] is True and staged[0]["mcp_search_query"] == "want"
        resume = PcGatewayAction({**gateway, "arguments": {"job_id": job}})
        decision = resume.decision([])
        step = driver._make_pc_file_handler(tool_id=tool, op="list", **options)
        output = await step(decision["arguments"])
        answer = json.loads(resume.decision([{"tool_id": tool, "output": output}])["answer"])
        assert answer["status"] == "completed"
        assert [item["path"] for item in answer["output"]["items"]] == ["E:/sample/Wanted.txt"]
        assert "unprojected" not in str(answer) and "other.txt" not in str(answer)
        assert modes.count("dispatch") == 1
    finally:
        driver._PC_QUERY_OWNER.reset(selected)
        driver.PC_QUERY_RUN_SCOPE.reset(scope)
