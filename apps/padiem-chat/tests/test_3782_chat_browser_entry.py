"""Chat's browser entry uses the existing owner/device grant and engine bridge."""
import asyncio
from types import SimpleNamespace

import pytest

from app import chat_pc_drive as lane
from app.orchestration_bridge import B62EngineOrchestrationBridge
from _support import pc_http_boundary as boundary


def test_browser_plan_is_closed_and_model_cannot_widen_it():
    plan = lane.chat_pc_plan_for_tool("browser")
    assert plan is not None
    assert plan["agent_id"] == lane.CHAT_PC_QUERY_AGENT_ID
    assert [step["tool_id"] for step in plan["steps"]] == [
        "claw.pc.browser_open", "claw.pc.browser_read",
        "claw.pc.browser_screenshot", "claw.pc.browser_act",
    ]
    assert lane._tool_arguments_for_plan(plan, boundary.DEVICE) == {
        "browser": {"device_id": boundary.DEVICE},
    }
    assert lane._declared_plan_for_tool("browser", lane.chat_pc_plan_for_tool("files_write")) == plan
    assert "browser" in {tool.name for tool in lane.pc_tools_for_turn("example.com 열어서 제목 알려 줘")}
    assert "files_write" not in {tool.name for tool in lane.pc_tools_for_turn("example.com 열어서 제목 알려 줘")}


def test_browser_coarse_tool_stages_multi_command_run_and_preserves_provenance(monkeypatch):
    app, bridge, store = boundary._wire(monkeypatch)
    request = boundary.chat_request({}, store, app.state.b14_client, app=app)
    monkeypatch.setattr(lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(lane, "current_user_id", lambda request: boundary.OWNER)
    text = "example.com 열어서 제목 알려 줘"

    async def browser_command_done(*, user_id, run_id):
        # The answer stands only on a browser command this run really finished.
        return {"dispatches": [{"state": "done", "kind": "command", "exit_code": 0,
                                "tool_request_ref": "pc_browser:" + run_id}]}

    store.get_oracle_mesh_run_open_state = browser_command_done
    store.get_oracle_mesh_run_correlation = browser_command_done
    result = asyncio.run(lane.execute_chat_pc_drive_lane(
        request, user_text=text, selected_tool="browser", skill=None, model_id="m", conversation_id=None))
    assert result == ("ok", "chat_" + "s" * 32)
    sent = bridge.requests[0]
    assert sent["tool_arguments"] == {"browser": {"device_id": boundary.DEVICE}}
    assert sent["agent_plan"] == lane.chat_pc_plan_for_tool("browser")
    assert sent["pc_action_context"][-1] == {"role": "user", "content": text}
    assert store.staged[0]["action"] == "pc_browser_query"
    assert app.state.b14_client.calls == []


@pytest.mark.parametrize("root_state", ["none", "unavailable"])
async def test_native_browser_scope_needs_device_grant_but_no_folder(monkeypatch, root_state):
    app, bridge, store = boundary._wire(monkeypatch)
    async def files_target(*args, **kwargs):
        if root_state == "unavailable":
            raise RuntimeError("file root is unavailable")
        return None, object()
    monkeypatch.setattr("app.oracle_mesh_read_return_routes._engine_pc_files_target", files_target)
    app.state.b14_client = boundary.RecordingModel()
    request = boundary.chat_request({}, store, app.state.b14_client, app=app)
    text = "브라우저로 example.com 열어서 제목 알려 줘"
    context = await lane.resolve_chat_pc_stream_context(request, uid=boundary.OWNER, user_text=text)
    response = await boundary._post(app, text, pc_run_id=boundary.PC_RUN)
    assert response.status_code == 200, response.text
    assert "browser" in {tool.name for tool in app.state.b14_client.calls[0]["tools"]}
    assert context is not None
    assert context["pc_tools"] == {
        "device_id": boundary.DEVICE, "allowed_scopes": ["query_drives", "browser"],
    }
    assert not bridge.requests and not store.staged


async def test_wrong_device_still_withholds_browser_authority(monkeypatch):
    app, bridge, store = boundary._wire(monkeypatch)
    app.state.b14_client.tool = "browser"
    response = await boundary._post(app, "example.com 열어 줘", device_id=boundary.OTHER_DEVICE)
    assert response.status_code == 200
    assert boundary.sse_frames(response.text)[-1][1]["error"]["code"] == "chat_pc_selection_stale"
    assert not bridge.requests and not store.staged


def test_real_bridge_accepts_native_browser_scope_and_keeps_subject_device():
    request = B62EngineOrchestrationBridge.build_engine_request(
        user_id="usr_chat_3782", messages=({"role": "user", "content": "example.com 열어 줘"},),
        skill=SimpleNamespace(id="auto", title="Chat", description="Chat", system_instruction=None,
                              task_type="general", optimize_for="balanced", max_tokens=None),
        model_id="fixture/model", conversation_id=None,
        subject_id="sub_" + "a" * 32, session_id=boundary.PC_RUN,
        pc_tools={"device_id": boundary.DEVICE, "allowed_scopes": ["browser"]},
    )
    assert request["subject_id"] == "sub_" + "a" * 32
    assert request["pc_tools"] == {"device_id": boundary.DEVICE, "allowed_scopes": ["browser"]}


def test_file_lane_ops_are_unchanged_and_exclude_browser():
    from app.oracle_mesh_read_return_routes import _PC_FILES_OPS
    assert not any("browser" in op for op in _PC_FILES_OPS)
    from app.history import is_multi_command_action
    assert is_multi_command_action("pc_browser_query")


@pytest.mark.parametrize("sentence", ["example.com 열어서 제목 알려 줘", "브라우저 페이지 캡처해 줘"])
def test_the_guides_browser_sentences_are_offered_the_browser_tool(sentence):
    """The help page offers these; the model picks among the tools a connected PC's turn declares."""
    assert "browser" in {tool.name for tool in lane.pc_tools_for_turn(sentence)}


def test_the_guides_file_sentence_has_a_file_tool_with_no_browser_step():
    assert {"files", "browser"} <= {tool.name for tool in lane.pc_tools_for_turn("내 PC notes/report.txt 읽어줘")}
    assert not any("browser" in step["tool_id"] for step in lane.chat_pc_plan_for_tool("files")["steps"])
