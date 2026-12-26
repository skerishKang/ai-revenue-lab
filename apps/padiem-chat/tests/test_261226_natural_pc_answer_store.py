"""운영 저장소 모양에서도 고정 PC 자연어 질문 세 개가 쉬운 답으로 저장된다."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from _support.migrated_db_template import apply_copied_migrations
from _support.pc_owner_crosscheck import active_owner_pairing, verified_4139_owner  # noqa: F401
from app import chat_pc_front
from app import mcp_gateway_execution as execution
from app import mcp_gateway_shell as shell
from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_read_return_routes as return_routes
from app import oracle_mesh_result_routes as result_routes
from app.claw_general_pc_intent import (
    _DATABASE_SEARCH_QUERY, _DRIVE_LIST_QUERY, _HOSTNAME_QUERY,
)
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.queue_store_proxy import QueueForwardingHistoryStore

OWNER = "product-user-1"
ACCOUNT = "account-oracle-1"
WORKSPACE = "connector-ws-1"
TENANT_WS = "tenant-ws-1"
DEVICE = "device-oracle-1"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
SECRET = "deployment-channel-secret-value-261226"
TOKEN = "token-fixture-261226"
HOST_OUTPUT = "FAKE-HOST.example\r\n"
DRIVE_OUTPUT = json.dumps({
    "Name": "C", "Root": "C:\\", "Used": 104953622528, "Free": 22032584704,
})
DATABASE_OUTPUT = "C:\\Data\\orders.db\r\nC:\\Data\\archive.sqlite\r\n"
HOST_ANSWER = "이 PC의 이름은 FAKE-HOST.example입니다."
DRIVE_ANSWER = "드라이브\n- C: 전체 118GB 중 21GB 남음"
DATABASE_ANSWER = (
    "C드라이브에서 찾은 데이터베이스 파일\n"
    "C:\\Data\\orders.db\nC:\\Data\\archive.sqlite"
)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


class _Bucket:
    """Private original storage used by the real store path."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    async def put(self, key, payload, **_kwargs):
        self.objects[key] = bytes(payload)


class _SameStoreDoor:
    """Queue door that answers from the same real D1 store underneath."""

    def __init__(self, inner):
        self._inner = inner

    async def call(self, method, **arguments):
        if method == "create_oracle_mesh_dispatch" and "turn_bound" in arguments:
            # The real queue server consumes this Chat-turn flag; the inner D1
            # store keeps the same row without it.
            bound = arguments.pop("turn_bound")
            if type(bound) is not bool:
                raise TypeError("turn_bound must be a boolean")
        return await getattr(self._inner, method)(**arguments)


def _wrapped_store(connection):
    inner = D1HistoryStore(SqliteD1(connection), full_context_bucket=_Bucket())
    return QueueForwardingHistoryStore(inner, _SameStoreDoor(inner)), inner


def _connection():
    connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    apply_copied_migrations(connection)
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute(
        "INSERT INTO users (id,auth_provider,provider_subject,email,created_at,updated_at) "
        "VALUES (?,'google',?,'owner@example.test','2026-01-01','2026-01-01')",
        (OWNER, "subject-" + OWNER),
    )
    return connection


class _Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        del session_id
        return {"account_ref": ACCOUNT, "workspace_ref": WORKSPACE}


class _Request:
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
        control_plane_identity_authority=_Identity(),
        history_store=store,
        pc_device_pairing_store=active_owner_pairing(OWNER, DEVICE),
        mcp_response_deadline=-1,
    )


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


def _save_result(connection, store, run_id, output, *, termination="exited", exit_code=0):
    row = _dispatch_row(connection, run_id)
    nonce = "nonce-" + run_id[-12:]
    digest = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    assert _run(store.claim_oracle_mesh_dispatch(
        dispatch_id=row["dispatch_id"], nonce_sha256=digest,
    )) is True
    response = _run(result_routes.oracle_mesh_read_result(
        _Request(_result_body(row["dispatch_id"], nonce, output,
                              termination=termination, exit_code=exit_code),
                 _state(store), secret=SECRET),
    ))
    assert response.status_code == 200, response.body
    messages = connection.execute(
        "SELECT role, content FROM messages WHERE conversation_id=("
        "SELECT conversation_id FROM claw_run_history WHERE run_id=?) ORDER BY sequence_number",
        (run_id,),
    ).fetchall()
    return row, [dict(item) for item in messages]


def _ask_chat(connection, store, question):
    response = _run(chat_pc_front.answer_pc_command(
        _Request({}, _state(store)), uid=OWNER, raw={}, user_text=question,
        conversation_id=None, store=store,
        pc_context={"workspace_id": TENANT_WS, "pc_tools": {"device_id": DEVICE}},
    ))
    assert response is not None and response.status_code == 200, response.body
    run_id = json.loads(response.body)["run_id"]
    saved = connection.execute(
        "SELECT content FROM messages WHERE role='user' AND conversation_id=("
        "SELECT conversation_id FROM claw_run_history WHERE run_id=?)",
        (run_id,),
    ).fetchone()
    assert saved is not None and saved["content"] == question
    return run_id


@pytest.mark.no_model
@pytest.mark.parametrize(("question", "command", "output", "termination", "exit_code", "expected"), [
    ("내 PC hostname 알려줘", _HOSTNAME_QUERY, HOST_OUTPUT, "exited", 0, HOST_ANSWER),
    ("내 PC 드라이브 목록 보여줘", _DRIVE_LIST_QUERY, DRIVE_OUTPUT,
     "no_exit_code", None, DRIVE_ANSWER),
    ("내 PC에 데이터베이스가 있나?", _DATABASE_SEARCH_QUERY, DATABASE_OUTPUT,
     "exited", 0, DATABASE_ANSWER),
])
def test_wrapped_real_store_natural_question_answers_in_plain_words(
    monkeypatch, question, command, output, termination, exit_code, expected,
):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        run_id = _ask_chat(connection, store, question)
        row, messages = _save_result(
            connection, store, run_id, output,
            termination=termination, exit_code=exit_code,
        )
        assert row["command_text"] == command
        assert messages[-1]["content"] == expected
        assert output not in messages[-1]["content"]
    finally:
        connection.close()


@pytest.mark.no_model
def test_wrapped_real_store_backtick_command_keeps_raw_answer(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        run_id = _ask_chat(connection, store, "내 PC에서 `hostname.exe` 실행해줘")
        row, messages = _save_result(connection, store, run_id, HOST_OUTPUT)
        answer = messages[-1]["content"]
        assert "명령: " + row["command_text"] in answer
        assert "--- 출력 1/1 시작 ---" in answer and "--- 출력 끝 ---" in answer
        assert HOST_OUTPUT in answer
        assert "이 PC의 이름은" not in answer
    finally:
        connection.close()


@pytest.mark.no_model
def test_wrapped_real_store_connector_command_keeps_raw_answer(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        state = _state(store)
        retry_key = "retry-connector-hostname-261226"
        run_id, conversation_id = _run(execution._stage_mcp_shell_run(
            store, uid=OWNER, workspace_id=TENANT_WS, token_id=TOKEN,
            tool_name="pc_shell", retry_key=retry_key, new_run_id=lambda: "unused",
        ))
        session = SimpleNamespace(
            session_id="session.canonical.owner.1", tenant_id=TENANT_WS,
            subject=SimpleNamespace(subject_id=OWNER),
        )
        started = _run(shell.execute_pc_shell(
            _Request({}, state), uid=OWNER, subject_id=OWNER,
            workspace_id=TENANT_WS, device_id=DEVICE, run_id=run_id,
            session=session, conversation_id=conversation_id,
            arguments={"command": _HOSTNAME_QUERY, "mode": "user", "retry_key": retry_key},
            token_id=TOKEN,
        ))
        assert started["status"] == "queued", started
        row, messages = _save_result(connection, store, run_id, HOST_OUTPUT)
        assert row["command_text"].startswith('{"shell":')
        assert _HOSTNAME_QUERY in row["command_text"]
        answer = messages[-1]["content"]
        assert "명령: " + row["command_text"] in answer
        assert "--- 출력 1/1 시작 ---" in answer and "--- 출력 끝 ---" in answer
        assert HOST_OUTPUT in answer
        assert "이 PC의 이름은" not in answer
        run = connection.execute(
            "SELECT action FROM claw_run_history WHERE run_id=?", (run_id,),
        ).fetchone()
        assert run["action"] == "pc_files_query"
    finally:
        connection.close()
