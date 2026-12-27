"""#5015/#5573: 검증된 PC 도구 제안과 실제 모델 선택은 서로 다른 단계다."""
import pytest

from _support.pc_http_boundary import (
    DEVICE, OTHER_DEVICE, PC_RUN, PC_TEXT, PLAIN_TEXT, RecordingModel, _post, _wire, sse_frames,
)


@pytest.mark.parametrize("text", [PC_TEXT, PLAIN_TEXT])
async def test_no_wording_decides_whether_the_model_gets_pc_tools(monkeypatch, text):
    app, bridge, store = _wire(monkeypatch)
    model = app.state.b14_client = RecordingModel("일반 답변")
    response = await _post(app, text, device_id=DEVICE, pc_run_id=PC_RUN)
    assert response.status_code == 200, response.text
    assert sse_frames(response.text)[-1][0] == "done"
    assert len(model.calls) == 1
    call = model.calls[0]
    assert {tool.name for tool in call["tools"]} == {"files_list", "files", "files_write", "query_drives", "browser"}
    assert call["tool_choice"] == ("required" if text == PC_TEXT else "auto")
    assert "agent_plan" not in call and "tool_arguments" not in call
    assert not bridge.requests and not store.staged and not store.pending_turns


@pytest.mark.parametrize("options", [
    {"selected": False}, {"tools_declared": False},
    {"selected": None, "devices": False, "mesh_ready": False},
])
async def test_no_verified_entry_keeps_the_ordinary_answer(monkeypatch, options):
    app, bridge, store = _wire(monkeypatch, **options)
    model = app.state.b14_client = RecordingModel("일반 답변")
    response = await _post(app, PLAIN_TEXT, pc_run_id=PC_RUN)
    assert response.status_code == 200, response.text
    frames = sse_frames(response.text)
    assert frames[-1][0] == "done"
    assert [v["delta"] for k, v in frames if k == "delta"] == ["일반 답변"]
    assert len(model.calls) == 1 and not model.calls[0].get("tools")
    assert not bridge.requests and not store.staged


async def test_browser_handles_never_become_a_plan_or_execution_grant(monkeypatch):
    app, bridge, store = _wire(monkeypatch)
    response = await _post(app, PC_TEXT, device_id=OTHER_DEVICE, pc_run_id=PC_RUN)
    assert response.status_code == 200, response.text
    name, data = sse_frames(response.text)[-1]
    assert name == "error" and data["error"]["code"] == "chat_pc_selection_stale"
    assert not bridge.requests and not store.staged and not store.pending_turns


async def test_mesh_only_tool_call_reuses_verified_target_and_run(monkeypatch):
    app, bridge, store = _wire(monkeypatch, devices=False)
    response = await _post(app, PC_TEXT, pc_run_id=PC_RUN)
    assert response.status_code == 200, response.text
    assert len(app.state.b14_client.calls) == len(bridge.requests) == len(store.staged) == 1
    assert bridge.requests[0]["tool_arguments"] == {"files_list": {"device_id": DEVICE}}
    assert bridge.requests[0]["session_id"] == store.staged[0]["run_id"] == PC_RUN
