"""The connector's registered drive path reaches the PC under its signed scope."""
import asyncio
import json

import pytest

from _support import pc_read_dispatch as fixture
from app import oracle_mesh_engine_files as route
from app.history_constants import pc_scope_notice
from app.mcp_gateway_execution import _pc_relative_inside_roots, _registered_folder_rows
from kagent.pc_query_adapter import (
    CHAT_APP_ID, PC_REQUEST_SCOPE_TOOLS, StructuredPCQueryStepDriver,
)
from padiem_ai_core.tool_runtime import ToolAuthorizationContext


NODE = "node/test/registered-drives"
ROOTS = [{"label": name, "path": name} for name in ("C:", "D:", "E:", "G:")]
TARGET = "E:/sample/x.txt"
EDIT = {"old_text": "before", "new_text": "after", "replace_all": False}
OPERATIONS = [
    ("read", "files", {}),
    ("write", "files_write", {"content": "before"}),
    ("edit", "files_edit", EDIT),
]


@pytest.fixture
def state(monkeypatch):
    link = {**fixture._owner_link(NODE), "roots": ROOTS}
    return fixture._state(monkeypatch, links=[link])


def _claim(scope):
    tools = PC_REQUEST_SCOPE_TOOLS[scope]
    authorization = ToolAuthorizationContext(
        app_id=CHAT_APP_ID, agent_id="pc-query",
        granted_auth_scopes=tuple(tools), externally_authorized_tools=tuple(tools),
    )
    driver = StructuredPCQueryStepDriver(select_step=None, allowed_tool_ids=tools)
    driver.configure_request_scope(authorization, declared_plan=scope)
    driver._admit_request_scope({})
    return {**driver.scope_state["claim"], "app_id": CHAT_APP_ID}


def _dispatch(state, op, path, claim, fields):
    payload = fixture._base_payload(device_id=NODE, op=op, path=path,
                                    tool_call_ref=f"{fixture.RUN}:{op}_file:fixture", **fields)
    request = fixture._SignedRequest(state, payload, scope=claim)
    response = asyncio.run(route.oracle_mesh_engine_chat_files_call(request))
    return response.status_code, json.loads(response.body)


@pytest.mark.parametrize("op,scope,fields", OPERATIONS)
@pytest.mark.parametrize("path", [TARGET, r"E:\sample\x.txt"])
def test_registered_drive_resolves_to_same_pc_file(state, path, op, scope, fields):
    wire_path, location = _pc_relative_inside_roots(path, _registered_folder_rows(ROOTS))
    assert (wire_path, location) == (TARGET, "inside")
    claim = _claim(scope)
    status, body = _dispatch(state, op, wire_path, claim, fields)
    assert status == 200, body
    pinned = state.history_store.scopes[(fixture.OWNER, fixture.RUN)]
    assert pinned == claim and pc_scope_notice(pinned)
    row = state.history_store.rows[body["dispatch"]["dispatch_id"]]
    assert row["node_ref"] == NODE
    if op == "read":
        assert row["kind"] == "read" and row["file_path"] == TARGET
    else:
        assert row["kind"] == "command"
        assert f"$target = '{TARGET}'" in row["command_text"]
        assert f"$op = '{op}'" in row["command_text"]


@pytest.mark.parametrize("op,scope,fields", OPERATIONS)
@pytest.mark.parametrize("path", ["Z:/sample/x.txt", "E:/../x.txt"])
def test_outside_path_refused_at_both_boundaries(state, op, scope, fields, path):
    assert _pc_relative_inside_roots(path, _registered_folder_rows(ROOTS)) == (None, "outside")
    status, body = _dispatch(state, op, path, _claim(scope), fields)
    assert status == 422 and body["error"]["code"] == "oracle_mesh_file_path_invalid"
    assert not state.history_store.rows


def test_edit_scope_cannot_authorize_a_whole_file_write(state):
    claim = _claim("files_edit")
    assert claim["ops"] == ["edit"]
    status, body = _dispatch(state, "write", TARGET, claim, {"content": "replacement"})
    assert status == 403 and body["error"]["code"] == "pc_scope_denied"
    assert not state.history_store.rows


@pytest.mark.parametrize("fields,expected_status,expected_code", [
    ({"old_text": "before", "replace_all": False}, 400, "claw_engine_files_invalid_body"),
    ({**EDIT, "destination": "E:/different.txt"}, 400, "claw_engine_files_invalid_body"),
    ({**EDIT, "replace_all": None}, 422, "oracle_mesh_file_edit_invalid"),
])
def test_edit_dispatch_body_keeps_its_exact_contract(state, fields, expected_status, expected_code):
    status, body = _dispatch(state, "edit", TARGET, _claim("files_edit"), fields)
    assert (status, body["error"]["code"]) == (expected_status, expected_code)
    assert not state.history_store.rows
