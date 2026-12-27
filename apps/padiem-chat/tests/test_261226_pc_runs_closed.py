"""#261226 — every way a PC run can end, on the real wrapped store shape.

Each case runs against a real D1HistoryStore wrapped by QueueForwardingHistoryStore,
the real queue state projection, the real result route and the real Chat PC lane
judgement. The queue door answers from the same real store and records the queue
turn-end metadata a turn-bound dispatch gets on the queue service.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from _support import turn_save as turn_io
from _support.migrated_db_template import apply_copied_migrations
from _support.pc_owner_crosscheck import active_owner_pairing, verified_4139_owner  # noqa: F401
from app import chat_pc_drive as lane
from app import claw_routes
from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_read_return_routes as return_routes
from app import oracle_mesh_result_routes as result_routes
from app import pc_file_exchange_routes as exchange
from app.chat_pc_errors import ChatPCApprovalPause, ChatPCDriveError
from app.chat_pc_tool_turn import chat_pc_tool_frames
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.history_pc_answer import unfinished_text
from app.history_pc_run_state import settle_open_pc_run
from app.orchestration_bridge import B62EngineOrchestrationBridge, B62OrchestrationError
from app.queue_store_proxy import QueueForwardingHistoryStore

OWNER = "product-user-1"
ACCOUNT = "account-oracle-1"
WORKSPACE = "connector-ws-1"
TENANT_WS = "tenant-ws-1"
DEVICE = "device-oracle-1"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
SECRET = "deployment-channel-secret-value-261226"
HASH = "a" * 64


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


class _Bucket:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    async def put(self, key, payload, **_kwargs):
        self.objects[key] = bytes(payload)

    async def get(self, key):
        return self.objects.get(key)


class _SameStoreDoor:
    """Queue door that answers from the same real D1 store and keeps turn metadata."""

    def __init__(self, inner, connection, calls=None):
        self._inner = inner
        self._connection = connection
        self.calls = calls if calls is not None else []

    async def call(self, method, **arguments):
        self.calls.append(method)
        bound = False
        if method == "create_oracle_mesh_dispatch" and "turn_bound" in arguments:
            bound = arguments.pop("turn_bound")
            if type(bound) is not bool:
                raise TypeError("turn_bound must be a boolean")
        result = await getattr(self._inner, method)(**arguments)
        if method == "create_oracle_mesh_dispatch" and bound and isinstance(result, dict):
            self._connection.execute(
                "INSERT OR IGNORE INTO queue_background_dispatch"
                "(dispatch_id, background, turn_ends_at) VALUES (?, 0, ?)",
                (result["dispatch_id"], result.get("expires_at")),
            )
        return result


def _wrapped_store(connection, calls=None):
    inner = D1HistoryStore(SqliteD1(connection), full_context_bucket=_Bucket())
    return QueueForwardingHistoryStore(inner, _SameStoreDoor(inner, connection, calls)), inner


def _connection():
    connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    apply_copied_migrations(connection)
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute(
        "CREATE TABLE queue_background_dispatch ("
        "dispatch_id TEXT PRIMARY KEY, background INTEGER DEFAULT 0, "
        "job_operation_json TEXT, turn_ends_at TEXT)"
    )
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


def _stamp(minutes: int) -> str:
    moment = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _stage_run(store, run_id, *, action="pc_files_query", conversation_id=None):
    return _run(store.record_chat_pc_drive_run(
        user_id=OWNER, run_id=run_id, workspace_id=TENANT_WS,
        user_text="PC에서 파일을 찾아줘", conversation_id=conversation_id,
        action=action, title_prefix="PC 파일 탐색: ",
    ))


def _dispatch_args(run_id, *, suffix, call_ref, command, expires_at):
    return {
        "user_id": OWNER, "run_id": run_id,
        "command_id": "oracle_mesh_cmd_" + suffix,
        "tool_request_ref": call_ref,
        "request_id": "oracle_mesh_req_" + suffix,
        "revision_ref": "oracle_mesh_rev_" + suffix,
        "evidence_ref": None, "request_fingerprint": HASH,
        "account_ref": ACCOUNT, "workspace_ref": WORKSPACE,
        "device_id": DEVICE, "binding_ref": None, "node_ref": NODE,
        "root_ref": "meshcentral_private_trial",
        "path_relative": "meshcentral-padiem-trial.txt",
        "file_path": "C:/meshcentral-padiem-trial.txt",
        "expires_at": expires_at, "kind": "command", "command_text": command,
        "read_only": True, "tool_call_ref": call_ref,
    }


def _stage_dispatch(
    connection, store, run_id, *, suffix="1", command="Get-ChildItem -Force",
    expires_at=None, turn_bound=True, queue_turn_ends=None,
):
    now = datetime.now(timezone.utc)
    expiration = expires_at or (now + timedelta(minutes=10)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")
    row = _run(store.create_oracle_mesh_dispatch(
        **_dispatch_args(
            run_id, suffix=suffix, call_ref=f"{run_id}:call:{suffix}",
            command=command, expires_at=expiration,
        ),
        turn_bound=turn_bound,
    ))
    if queue_turn_ends is not None:
        connection.execute(
            "UPDATE queue_background_dispatch SET turn_ends_at=? WHERE dispatch_id=?",
            (queue_turn_ends, row["dispatch_id"]),
        )
    return row


def _claim(store, dispatch_id, nonce):
    digest = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    assert _run(store.claim_oracle_mesh_dispatch(
        dispatch_id=dispatch_id, nonce_sha256=digest,
    )) is True


def _result_body(dispatch_id, nonce, output, *, termination="exited", exit_code=0):
    raw = output.encode("utf-8")
    return {
        "dispatch_id": dispatch_id, "nonce": nonce, "node_ref": NODE,
        "termination": termination, "exit_code": exit_code,
        "content_utf8": output, "content_sha256": hashlib.sha256(raw).hexdigest(),
        "content_bytes": len(raw),
    }


def _deliver(store, dispatch_id, nonce, output, *, termination="exited", exit_code=0):
    response = _run(result_routes.oracle_mesh_read_result(
        _Request(_result_body(
            dispatch_id, nonce, output, termination=termination, exit_code=exit_code,
        ), _state(store), secret=SECRET),
    ))
    return response


def _pending_request(monkeypatch, store, run_id):
    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)
    return SimpleNamespace(
        path_params={"run_id": run_id},
        app=SimpleNamespace(state=SimpleNamespace(history_store=store)),
    )


def _pending_body(monkeypatch, store, run_id):
    response = _run(claw_routes.claw_pending_result(
        _pending_request(monkeypatch, store, run_id),
    ))
    assert response.status_code == 200, response.body
    return json.loads(response.body)["result"]


def _run_row(connection, run_id):
    row = connection.execute(
        "SELECT status, result_summary FROM claw_run_history WHERE run_id=?", (run_id,),
    ).fetchone()
    assert row is not None
    return dict(row)


def _assistant_messages(connection, run_id):
    rows = connection.execute(
        "SELECT content FROM messages WHERE conversation_id=("
        "SELECT conversation_id FROM claw_run_history WHERE run_id=?) "
        "AND role='assistant' ORDER BY sequence_number", (run_id,),
    ).fetchall()
    return [row["content"] for row in rows]


def test_261226_model_answers_without_pc_tool_leaves_no_open_run(monkeypatch):
    turn_io.sign_in(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        model = turn_io.ScriptedModel(("PC 도구 없이 답한 글입니다", "done"))
        status, text = _run(turn_io.post(
            turn_io.chat_app(store, model), "/api/chat/stream", turn_io.body(),
        ))
        assert status == 200, text
        assert "PC 도구 없이 답한 글입니다" in text
        assert connection.execute(
            "SELECT COUNT(*) FROM claw_run_history WHERE status IN ('pending','running')",
        ).fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM claw_run_history").fetchone()[0] == 0
    finally:
        connection.close()


class _RefusingBridge(B62EngineOrchestrationBridge):
    def __init__(self):
        super().__init__(client=object(), store=object())
        self.ready = True

    async def start(self, **_fields):
        raise B62OrchestrationError(
            "pc_files_path_invalid", "허용된 범위 밖입니다.", status_code=400,
        )


def test_261226_refusal_before_dispatch_closes_the_run(monkeypatch):
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)

        async def owner(request, uid):
            del request, uid
            return SimpleNamespace(session_id="sess"), "sub_1", TENANT_WS

        monkeypatch.setattr(lane, "auth_ready", lambda request: True)
        monkeypatch.setattr(lane, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(lane, "_resolve_chat_owner", owner)
        request = SimpleNamespace(
            state=SimpleNamespace(),
            app=SimpleNamespace(state=SimpleNamespace(
                orchestration_bridge=_RefusingBridge(), pc_delegation_store=None,
                history_store=store,
            )),
        )
        run_id = "chat_pcq_" + "1" * 32
        answer, _cid = _run(lane._execute_chat_pc_files_lane(
            request, store=store, uid=OWNER, subject_id="sub_1",
            workspace_id=TENANT_WS, user_text="허용 밖 폴더 보여줘",
            skill=SimpleNamespace(id="auto"), model_id="example/alpha",
            conversation_id=None, device_id=DEVICE,
            additional_system_context="", run_id=run_id,
            agent_plan=lane.build_chat_pc_files_agent_plan(), result_wait_seconds=5.0,
        ))
        assert answer == lane.PC_PATH_SCOPE_GUIDANCE
        assert _run_row(connection, run_id)["status"] == "failed"
        assert connection.execute(
            "SELECT COUNT(*) FROM oracle_mesh_dispatch WHERE run_id=?", (run_id,),
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_261226_no_reply_waits_for_the_turn_and_a_late_result_is_still_an_answer(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        run_id = "chat_pcq_" + "2" * 32
        _stage_run(store, run_id)
        row = _stage_dispatch(connection, store, run_id)
        nonce = "nonce-no-reply"
        _claim(store, row["dispatch_id"], nonce)
        connection.execute(
            "UPDATE oracle_mesh_dispatch SET state='failed', termination='no_reply' "
            "WHERE dispatch_id=?", (row["dispatch_id"],),
        )
        first = _pending_body(monkeypatch, store, run_id)
        assert first["status"] == "result_unconfirmed"
        assert _run_row(connection, run_id)["status"] == "pending"

        response = _deliver(store, row["dispatch_id"], nonce, "LATE PC OUTPUT\n")
        assert response.status_code == 200, response.body
        assert _run_row(connection, run_id)["status"] == "running"
        assert any("LATE PC OUTPUT" in text for text in _assistant_messages(connection, run_id))

        connection.execute(
            "UPDATE queue_background_dispatch SET turn_ends_at=? WHERE dispatch_id=?",
            ("2026-01-01T00:00:00.000Z", row["dispatch_id"]),
        )
        _pending_body(monkeypatch, store, run_id)
        assert _run_row(connection, run_id)["status"] == "completed"
        late = _pending_body(monkeypatch, store, run_id)
        # The command ended and nobody answered: its raw output is a record, not an answer.
        assert late["status"] == "failed"
        assert late["answer"] == unfinished_text("pc_files_query", 1)
    finally:
        connection.close()


def test_261226_member_stop_cancels_and_a_late_result_never_turns_it_into_success(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        run_id = "chat_pcq_" + "3" * 32
        cid = _stage_run(store, run_id)
        row = _stage_dispatch(connection, store, run_id)
        nonce = "nonce-stop"
        _claim(store, row["dispatch_id"], nonce)

        async def owner(request):
            del request
            return SimpleNamespace(session_id="sess"), OWNER, TENANT_WS

        monkeypatch.setattr(exchange, "_owner", owner)
        response = _run(exchange.pc_file_exchange_cancel(
            _Request({"run_id": run_id}, _state(store)),
        ))
        assert response.status_code == 200, response.body
        assert _run_row(connection, run_id)["status"] == "cancelled"

        late = _deliver(
            store, row["dispatch_id"], nonce, "AFTER STOP\n",
            termination="cancelled", exit_code=None,
        )
        assert late.status_code == 200, late.body
        assert _run_row(connection, run_id)["status"] == "cancelled"
        assert any("AFTER STOP" in text for text in _assistant_messages(connection, run_id))
    finally:
        connection.close()


def test_261226_screen_left_keeps_the_work_open_until_the_result_closes_it(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        run_id = "chat_pcq_" + "4" * 32
        _stage_run(store, run_id)
        row = _stage_dispatch(connection, store, run_id)
        nonce = "nonce-screen-left"
        _claim(store, row["dispatch_id"], nonce)
        assert _run(store.update_claw_run_status(OWNER, run_id, "running")) is True
        guard = SimpleNamespace(settled=False, failed=False)

        async def guard_fail(_text):
            guard.failed = True

        guard.fail = guard_fail

        async def leaving_call():
            raise asyncio.CancelledError()

        async def collect():
            frames = chat_pc_tool_frames(
                leaving_call(), request=SimpleNamespace(), tool_name="files", run_id=run_id,
                progress=SimpleNamespace(frame=lambda *a, **k: None),
                answer_started=lambda: None, guard=guard, store=store, uid=OWNER,
                timing=SimpleNamespace(set_outcome=lambda value: None),
                done_fields=lambda **value: {},
                scope_notice=_none_async,
            )
            with pytest.raises(asyncio.CancelledError):
                async for _frame in frames:
                    pass

        _run(collect())
        assert guard.settled is True and guard.failed is False
        assert _run_row(connection, run_id)["status"] == "running"

        connection.execute(
            "UPDATE queue_background_dispatch SET turn_ends_at=? WHERE dispatch_id=?",
            ("2026-01-01T00:00:00.000Z", row["dispatch_id"]),
        )
        response = _deliver(store, row["dispatch_id"], nonce, "RESULT AFTER LEAVE\n")
        assert response.status_code == 200, response.body
        assert _run_row(connection, run_id)["status"] == "completed"
        assert any("RESULT AFTER LEAVE" in text
                   for text in _assistant_messages(connection, run_id))
    finally:
        connection.close()


async def _none_async():
    return None


def test_261226_late_result_after_the_answer_window_closes_the_run(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        run_id = "chat_pcq_" + "5" * 32
        _stage_run(store, run_id)
        row = _stage_dispatch(connection, store, run_id)
        nonce = "nonce-late-window"
        _claim(store, row["dispatch_id"], nonce)
        assert _run(store.update_claw_run_status(OWNER, run_id, "running")) is True
        connection.execute(
            "UPDATE queue_background_dispatch SET turn_ends_at=? WHERE dispatch_id=?",
            ("2026-01-01T00:00:00.000Z", row["dispatch_id"]),
        )
        response = _deliver(store, row["dispatch_id"], nonce, "LATE WINDOW OUTPUT\n")
        assert response.status_code == 200, response.body
        assert _run_row(connection, run_id)["status"] == "completed"
        assert any("LATE WINDOW OUTPUT" in text
                   for text in _assistant_messages(connection, run_id))
    finally:
        connection.close()


def test_261226_answer_save_failure_closes_the_run_without_hiding_the_result(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, inner = _wrapped_store(connection)
        run_id = "chat_pcq_" + "6" * 32
        cid = _stage_run(store, run_id)
        row = _stage_dispatch(connection, store, run_id)
        nonce = "nonce-answer-save"
        _claim(store, row["dispatch_id"], nonce)
        response = _deliver(store, row["dispatch_id"], nonce, "VERIFIED BEFORE ANSWER\n")
        assert response.status_code == 200, response.body
        assert _run_row(connection, run_id)["status"] == "running"

        async def broken_seal(**_kwargs):
            raise RuntimeError("answer message store failed")

        monkeypatch.setattr(inner, "seal_run_terminal", broken_seal)
        with pytest.raises(ChatPCDriveError):
            _run(lane.settle_pc_lane_result(
                SimpleNamespace(), store=store, uid=OWNER, lane_run_id=run_id,
                agent_plan=lane.build_chat_pc_files_agent_plan(),
                outcome=SimpleNamespace(
                    answer="정리한 답", orchestration={"pc_outcome": "completed"},
                ),
                staged_conversation_id=cid,
            ))
        assert _run_row(connection, run_id)["status"] == "failed"
        late = _pending_body(monkeypatch, store, run_id)
        assert late["status"] == "failed"
        assert late["answer"] == unfinished_text("pc_files_query", 1)
        assert any("VERIFIED BEFORE ANSWER" in text for text in _assistant_messages(connection, run_id))
    finally:
        connection.close()


def test_261226_unanswered_approval_pause_waits_then_times_out(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        run_id = "chat_pcq_" + "7" * 32
        cid = _stage_run(store, run_id)
        with pytest.raises(ChatPCApprovalPause):
            _run(lane.settle_pc_lane_result(
                SimpleNamespace(), store=store, uid=OWNER, lane_run_id=run_id,
                agent_plan=lane.build_chat_pc_files_agent_plan(),
                outcome=SimpleNamespace(
                    answer="이 파일을 바꿀까요?",
                    orchestration={"approval_pause": {"pause_id": "pause-1"}},
                ),
                staged_conversation_id=cid,
            ))
        assert _run_row(connection, run_id)["status"] == "waiting_approval"
        connection.execute(
            "UPDATE claw_run_history SET created_at=? WHERE run_id=?",
            ("2026-01-01T00:00:00.000Z", run_id),
        )
        listed = _run(store.list_recent_claw_runs(OWNER, conversation_id=cid))
        assert listed and listed[0]["run_id"] == run_id
        assert listed[0]["status"] == "timed_out"
        assert _run_row(connection, run_id)["status"] == "timed_out"
    finally:
        connection.close()


def test_261226_server_restart_closes_orphans_on_owner_reads(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        first_store, _inner = _wrapped_store(connection)
        no_dispatch_run = "chat_pcq_" + "8" * 32
        _stage_run(first_store, no_dispatch_run)
        connection.execute(
            "UPDATE claw_run_history SET updated_at=? WHERE run_id=?",
            ("2026-01-01T00:00:00.000Z", no_dispatch_run),
        )
        expired_run = "chat_pcq_" + "9" * 32
        _stage_run(first_store, expired_run)
        connection.execute(
            "UPDATE claw_run_history SET updated_at=? WHERE run_id=?",
            ("2026-01-01T00:00:00.000Z", expired_run),
        )
        _stage_dispatch(
            connection, first_store, expired_run,
            expires_at="2026-01-01T00:00:00.000Z",
            queue_turn_ends="2026-01-01T00:00:00.000Z",
        )

        # A fresh store over the same data stands for the restarted server.
        restarted_store, _inner2 = _wrapped_store(connection)
        pending = _pending_body(monkeypatch, restarted_store, no_dispatch_run)
        assert pending["status"] == "failed"
        assert _run_row(connection, no_dispatch_run)["status"] == "failed"

        monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
        monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)
        request = SimpleNamespace(
            query_params={}, app=SimpleNamespace(state=SimpleNamespace(
                history_store=restarted_store,
            )),
        )
        response = _run(claw_routes.claw_runs_history(request))
        assert response.status_code == 200, response.body
        runs = {item["run_id"]: item for item in json.loads(response.body)["runs"]}
        assert runs[expired_run]["status"] == "failed"
        assert _run_row(connection, expired_run)["status"] == "failed"
    finally:
        connection.close()


def test_261226_two_commands_in_one_turn_wait_for_all_before_sealing(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        run_id = "chat_pcq_" + "a" * 32
        _stage_run(store, run_id)
        first = _stage_dispatch(connection, store, run_id, suffix="one",
                                command="Get-ChildItem A")
        second = _stage_dispatch(connection, store, run_id, suffix="two",
                                 command="Get-Content B")
        first_nonce, second_nonce = "nonce-one", "nonce-two"
        _claim(store, first["dispatch_id"], first_nonce)
        _claim(store, second["dispatch_id"], second_nonce)

        response = _deliver(store, first["dispatch_id"], first_nonce, "FIRST OUTPUT\n")
        assert response.status_code == 200, response.body
        assert _run_row(connection, run_id)["status"] == "running"

        connection.execute(
            "UPDATE queue_background_dispatch SET turn_ends_at=? WHERE dispatch_id IN (?,?)",
            ("2026-01-01T00:00:00.000Z", first["dispatch_id"], second["dispatch_id"]),
        )
        response = _deliver(store, second["dispatch_id"], second_nonce, "SECOND OUTPUT\n")
        assert response.status_code == 200, response.body
        assert _run_row(connection, run_id)["status"] == "completed"
        messages = _assistant_messages(connection, run_id)
        assert any("FIRST OUTPUT" in text for text in messages)
        assert any("SECOND OUTPUT" in text for text in messages)
    finally:
        connection.close()


def test_261226_two_runs_in_one_conversation_close_independently(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        done_run = "chat_pcq_" + "b" * 32
        cid = _stage_run(store, done_run)
        failed_run = "chat_pcq_" + "c" * 32
        _stage_run(store, failed_run, conversation_id=cid)
        done_dispatch = _stage_dispatch(
            connection, store, done_run, suffix="done",
            queue_turn_ends="2026-01-01T00:00:00.000Z",
        )
        failed_dispatch = _stage_dispatch(connection, store, failed_run, suffix="failed")
        done_nonce = "nonce-done"
        _claim(store, done_dispatch["dispatch_id"], done_nonce)
        _claim(store, failed_dispatch["dispatch_id"], "nonce-failed")
        connection.execute(
            "UPDATE oracle_mesh_dispatch SET state='failed', termination='no_reply' "
            "WHERE dispatch_id=?", (failed_dispatch["dispatch_id"],),
        )
        response = _deliver(store, done_dispatch["dispatch_id"], done_nonce, "DONE OUTPUT\n")
        assert response.status_code == 200, response.body
        assert _run_row(connection, done_run)["status"] == "completed"
        held = _pending_body(monkeypatch, store, failed_run)
        assert held["status"] == "result_unconfirmed"
        assert _run_row(connection, failed_run)["status"] == "pending"
        connection.execute(
            "UPDATE queue_background_dispatch SET turn_ends_at=? WHERE dispatch_id=?",
            ("2026-01-01T00:00:00.000Z", failed_dispatch["dispatch_id"]),
        )
        late = _pending_body(monkeypatch, store, failed_run)
        assert late["status"] == "failed"
        assert _run_row(connection, failed_run)["status"] == "failed"

        # The direct owner-read settlement leaves an already closed run alone.
        assert _run(settle_open_pc_run(store, user_id=OWNER, run_id=done_run)) is None
    finally:
        connection.close()


def test_261226_first_failure_keeps_the_run_open_until_the_answer(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        calls = []
        store, _inner = _wrapped_store(connection, calls)
        run_id = "chat_pcq_" + "d" * 32
        cid = _stage_run(store, run_id)
        failed = _stage_dispatch(connection, store, run_id, suffix="fail",
                                 command="Get-Content missing.txt")
        failed_nonce = "nonce-fail-first"
        _claim(store, failed["dispatch_id"], failed_nonce)
        response = _deliver(store, failed["dispatch_id"], failed_nonce,
                            "FIRST FAILED BODY\n", termination="exited", exit_code=1)
        assert response.status_code == 200, response.body
        assert _run_row(connection, run_id)["status"] == "running"
        assert any("FIRST FAILED BODY" in text
                   for text in _assistant_messages(connection, run_id))

        pending = _pending_body(monkeypatch, store, run_id)
        assert pending["status"] == "running"

        monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
        monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)
        calls.clear()
        request = SimpleNamespace(
            query_params={"conversation_id": cid},
            app=SimpleNamespace(state=SimpleNamespace(history_store=store)),
        )
        listed = _run(claw_routes.claw_runs_history(request))
        assert listed.status_code == 200, listed.body
        runs = {item["run_id"]: item for item in json.loads(listed.body)["runs"]}
        assert runs[run_id]["status"] == "running"
        assert _run_row(connection, run_id)["status"] == "running"
        assert calls == []

        second = _stage_dispatch(connection, store, run_id, suffix="ok",
                                 command="Get-Content present.txt")
        second_nonce = "nonce-second-ok"
        _claim(store, second["dispatch_id"], second_nonce)
        response = _deliver(store, second["dispatch_id"], second_nonce, "SECOND OUTPUT\n")
        assert response.status_code == 200, response.body
        assert _run_row(connection, run_id)["status"] == "running"
        assert _run_row(connection, run_id)["result_summary"]
        assert any("SECOND OUTPUT" in text
                   for text in _assistant_messages(connection, run_id))

        _run(lane._append_lane_answer(
            SimpleNamespace(), store, uid=OWNER, run_id=run_id,
            content="두 명령을 모두 확인한 답입니다.", raise_errors=True,
        ))
        assert _run_row(connection, run_id)["status"] == "completed"
        assert any("두 명령을 모두 확인한 답입니다." in text
                   for text in _assistant_messages(connection, run_id))
    finally:
        connection.close()


@pytest.mark.parametrize("via_follow", [False, True])
def test_261226_first_failure_then_success_completes_through_both_result_paths(
    monkeypatch, via_follow,
):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        store, _inner = _wrapped_store(connection)
        run_id = "chat_pcq_" + ("e" if via_follow else "f") * 32
        _stage_run(store, run_id)
        failed = _stage_dispatch(connection, store, run_id, suffix="fail",
                                 command="Get-Content missing.txt")
        failed_nonce = "nonce-failure"
        _claim(store, failed["dispatch_id"], failed_nonce)
        response = _deliver(store, failed["dispatch_id"], failed_nonce,
                            "FAILED BODY\n", termination="exited", exit_code=1)
        assert response.status_code == 200, response.body
        if via_follow:
            _run(result_routes.follow_stored_result(
                store, user_id=OWNER, dispatch_id=failed["dispatch_id"],
                tool_call_ref=f"{run_id}:call:fail",
            ))
        assert _run_row(connection, run_id)["status"] == "running"

        pending = _pending_body(monkeypatch, store, run_id)
        assert pending["status"] == "running"

        second = _stage_dispatch(connection, store, run_id, suffix="ok",
                                 command="Get-ChildItem -Force")
        second_nonce = "nonce-success"
        _claim(store, second["dispatch_id"], second_nonce)
        response = _deliver(store, second["dispatch_id"], second_nonce, "SUCCESS BODY\n")
        assert response.status_code == 200, response.body
        if via_follow:
            _run(result_routes.follow_stored_result(
                store, user_id=OWNER, dispatch_id=second["dispatch_id"],
                tool_call_ref=f"{run_id}:call:ok",
            ))
        assert _run_row(connection, run_id)["status"] == "running"

        _run(lane._append_lane_answer(
            SimpleNamespace(), store, uid=OWNER, run_id=run_id,
            content="실패한 명령 뒤 다시 확인해 답했습니다.", raise_errors=True,
        ))
        assert _run_row(connection, run_id)["status"] == "completed"
        messages = _assistant_messages(connection, run_id)
        assert any("FAILED BODY" in text for text in messages)
        assert any("SUCCESS BODY" in text for text in messages)
        assert any("실패한 명령 뒤 다시 확인해 답했습니다." in text for text in messages)
    finally:
        connection.close()


def test_261226_working_run_list_does_not_ask_the_queue(monkeypatch):
    _setup_auth(monkeypatch)
    connection = _connection()
    try:
        calls = []
        store, _inner = _wrapped_store(connection, calls)
        run_id = "chat_pcq_" + "1" * 32
        _stage_run(store, run_id)
        row = _stage_dispatch(connection, store, run_id)
        nonce = "nonce-working-list"
        _claim(store, row["dispatch_id"], nonce)
        assert _run_row(connection, run_id)["status"] == "pending"

        monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
        monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)
        calls.clear()
        request = SimpleNamespace(
            query_params={},
            app=SimpleNamespace(state=SimpleNamespace(history_store=store)),
        )
        response = _run(claw_routes.claw_runs_history(request))
        assert response.status_code == 200, response.body
        runs = {item["run_id"]: item for item in json.loads(response.body)["runs"]}
        assert runs[run_id]["status"] == "pending"
        assert _run_row(connection, run_id)["status"] == "pending"
        assert calls == []
    finally:
        connection.close()
