"""#10485 CTO follow-up: the real connector and Chat paths keep or use the gate."""
from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from app import mcp_gateway_execution as execution
from app import mcp_gateway_shell as shell
from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_read_return_routes as return_routes
from app import oracle_mesh_result_routes as result_routes
from app import chat_pc_front
from app.claw_general_pc_intent import _DRIVE_LIST_QUERY, _HOSTNAME_QUERY
from _support.multi_tool_result_storage import _database, _store
from _support.pc_owner_crosscheck import active_owner_pairing, verified_4139_owner  # noqa: F401

OWNER = "product-user-1"
ACCOUNT = "account-oracle-1"
WORKSPACE = "connector-ws-1"
TENANT_WS = "tenant-ws-1"
DEVICE = "device-oracle-1"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
SECRET = "deployment-channel-secret-value-261225"
TOKEN = "token-fixture-261225"
HOST_OUTPUT = "FAKE-HOST.example\r\n"
DRIVE_OUTPUT = json.dumps({
    "Name": "C", "Root": "C:\\", "Used": 104953622528, "Free": 22032584704,
})


class Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        del session_id
        return {"account_ref": ACCOUNT, "workspace_ref": WORKSPACE}


class Request:
    def __init__(self, data, state, *, secret=None):
        self.app = SimpleNamespace(state=state)
        raw = json.dumps(data).encode("utf-8")
        self.headers = {"content-type": "application/json", "content-length": str(len(raw))}
        if secret is not None:
            self.headers[return_routes.ORACLE_MESH_CHANNEL_HEADER] = secret
        self._data = raw

    async def body(self):
        return self._data


async def _verified(request):
    del request
    return SimpleNamespace(session_id="session.canonical.owner.1"), None


async def _workspace(request, uid):
    del request, uid
    return TENANT_WS


def _setup_auth(monkeypatch):
    monkeypatch.setattr(return_routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(result_routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(return_routes, "_verified_owner_request", _verified)
    monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", _verified)
    monkeypatch.setattr(return_routes, "_resolve_memory_workspace", _workspace)
    monkeypatch.setattr(mesh_dispatch, "_resolve_memory_workspace", _workspace)


def _state(store):
    source = return_routes.build_oracle_mesh_return_source(
        [{
            "account_ref": ACCOUNT, "device_id": DEVICE, "node_ref": NODE,
            "root_ref": "meshcentral_private_trial",
            "path_relative": "meshcentral-padiem-trial.txt",
            "file_path": "C:/meshcentral-padiem-trial.txt",
            "command_exec": True,
        }],
        SECRET, return_routes.EXECUTION_MODE_MESH,
    )
    return SimpleNamespace(
        oracle_mesh_return_source=source,
        control_plane_identity_authority=Identity(),
        history_store=store,
        pc_device_pairing_store=active_owner_pairing(OWNER, DEVICE),
        mcp_response_deadline=-1,
    )


def _database_for_owner():
    connection = _database()
    connection.execute("DELETE FROM users WHERE id=?", (OWNER,))
    connection.execute(
        "INSERT INTO users (id,auth_provider,provider_subject,email,created_at,updated_at) "
        "VALUES (?,'google',?,'owner@example.test','2026-01-01','2026-01-01')",
        (OWNER, "subject-" + OWNER),
    )
    connection.commit()
    return connection


def _dispatch_row(connection, run_id):
    row = connection.execute(
        "SELECT dispatch_id, user_id, run_id, node_ref, command_text, tool_call_ref "
        "FROM oracle_mesh_dispatch WHERE run_id=?",
        (run_id,),
    ).fetchone()
    assert row is not None
    return dict(row)


def _result_body(dispatch_id, nonce, output, *, termination="exited", exit_code=0):
    raw = output.encode("utf-8")
    return {
        "dispatch_id": dispatch_id, "nonce": nonce, "node_ref": NODE,
        "termination": termination, "exit_code": exit_code,
        "content_utf8": output, "content_sha256": hashlib.sha256(raw).hexdigest(),
        "content_bytes": len(raw),
    }


def _claim(store, row, nonce):
    digest = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    assert asyncio.run(store.claim_oracle_mesh_dispatch(
        dispatch_id=row["dispatch_id"], nonce_sha256=digest,
    )) is True


def _save_result(connection, store, run_id, output, *, termination="exited", exit_code=0):
    row = _dispatch_row(connection, run_id)
    nonce = "nonce-" + run_id[-12:]
    _claim(store, row, nonce)
    response = asyncio.run(result_routes.oracle_mesh_read_result(
        Request(_result_body(row["dispatch_id"], nonce, output,
                             termination=termination, exit_code=exit_code),
                _state(store), secret=SECRET),
    ))
    assert response.status_code == 200, response.body
    rows = connection.execute(
        "SELECT role, content FROM messages WHERE conversation_id=("
        "SELECT conversation_id FROM claw_run_history WHERE run_id=?) ORDER BY sequence_number",
        (run_id,),
    ).fetchall()
    return row, [dict(item) for item in rows]


@pytest.mark.parametrize("command,output,raw_piece", [
    (_HOSTNAME_QUERY, HOST_OUTPUT, HOST_OUTPUT.strip()),
    (_DRIVE_LIST_QUERY, DRIVE_OUTPUT, DRIVE_OUTPUT),
])
def test_real_connector_pc_shell_path_keeps_raw_answer(monkeypatch, command, output, raw_piece):
    _setup_auth(monkeypatch)
    connection = _database_for_owner()
    try:
        store = _store(connection)
        state = _state(store)
        retry_key = "retry-connector-" + command.replace(" ", "-")[:12]
        run_id, conversation_id = asyncio.run(execution._stage_mcp_shell_run(
            store, uid=OWNER, workspace_id=TENANT_WS, token_id=TOKEN,
            tool_name="pc_shell", retry_key=retry_key, new_run_id=lambda: "unused",
        ))
        session = SimpleNamespace(
            session_id="session.canonical.owner.1", tenant_id=TENANT_WS,
            subject=SimpleNamespace(subject_id=OWNER),
        )
        started = asyncio.run(shell.execute_pc_shell(
            Request({}, state), uid=OWNER, subject_id=OWNER,
            workspace_id=TENANT_WS, device_id=DEVICE, run_id=run_id,
            session=session, conversation_id=conversation_id,
            arguments={"command": command, "mode": "user", "retry_key": retry_key},
            token_id=TOKEN,
        ))
        assert started["status"] == "queued", started
        row, messages = _save_result(connection, store, run_id, output)
        assert row["command_text"].startswith('{"shell":')
        assert row["tool_call_ref"] is None
        assert command in row["command_text"]
        answer = messages[-1]["content"]
        assert raw_piece in answer
        assert "이 PC의 이름은" not in answer
        assert "의 드라이브" not in answer
        run = connection.execute(
            "SELECT action, title FROM claw_run_history WHERE run_id=?", (run_id,),
        ).fetchone()
        assert dict(run)["action"] == "pc_files_query"
        assert dict(run)["title"].startswith("외부 AI PC 작업: ")
        assert asyncio.run(store._chat_stream_turn(OWNER, run_id)) is None
    finally:
        connection.close()


def test_real_chat_natural_question_saves_plain_drive_answer(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _database_for_owner()
    try:
        store = _store(connection)
        state = _state(store)
        question = "내 PC 드라이브 목록 보여줘"
        pc_context = {
            "workspace_id": TENANT_WS,
            "pc_tools": {"device_id": DEVICE},
        }
        response = asyncio.run(chat_pc_front.answer_pc_command(
            Request({}, state), uid=OWNER, raw={}, user_text=question,
            conversation_id=None, store=store, pc_context=pc_context,
        ))
        assert response is not None and response.status_code == 200, response
        body = json.loads(response.body)
        run_id = body["run_id"]
        run = connection.execute(
            "SELECT action, title FROM claw_run_history WHERE run_id=?", (run_id,),
        ).fetchone()
        assert dict(run)["action"] == "pc_command"
        assert dict(run)["title"] == "Chat: " + question
        saved_question = connection.execute(
            "SELECT content FROM messages WHERE role='user' AND conversation_id="
            "(SELECT conversation_id FROM claw_run_history WHERE run_id=?)",
            (run_id,),
        ).fetchone()
        assert saved_question is not None
        assert saved_question["content"] == question
        turn = asyncio.run(store._chat_stream_turn(OWNER, run_id))
        assert turn is not None and turn["content"] == question
        _row, messages = _save_result(connection, store, run_id, DRIVE_OUTPUT)
        assert messages[-1]["content"] == "드라이브\n- C: 전체 118GB 중 21GB 남음"
        assert DRIVE_OUTPUT not in messages[-1]["content"]
    finally:
        connection.close()
