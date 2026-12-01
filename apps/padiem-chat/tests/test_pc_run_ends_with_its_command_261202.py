"""A connector run ends when its PC command ends.

A PC command's result moves its run to ``running`` and leaves the closing to
the lane that owns the run, which seals it with its answer. A run the connector
gateway staged has no such lane once the call has handed a job id back, and a
shell command never had one, so those runs stayed ``running`` after the work
was long over, and ``pending`` when the PC never answered.

These tests drive the real store over every committed migration, the real
result route and the real connector code, and check each way a command ends:
it succeeds, it fails, the PC stops answering, the owner stops it, and the
engine never takes it. They also check that another lane's run is left for its
own answer, and that a run with a command still open is not closed early.

Nothing waits or polls: each test drives one fixed sequence of calls.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from app import chat_pc_drive
from app import mcp_gateway_execution as execution
from app import mcp_gateway_shell as shell
from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_read_return_routes as routes
from app.history import HistoryError
from app.history_constants import CONNECTOR_RUN_TITLE_PREFIX
from app.orchestration_bridge import B62EngineOrchestrationBridge, B62OrchestrationError

from _support import mcp_gateway_execution as gateway_rig
from _support import mcp_pc_shell as shell_rig
from _support.multi_tool_result_storage import (
    ACCOUNT, CONVERSATION, DEVICE, NODE, OTHER_OWNER, OWNER, RUN, SECRET, TENANT_WS,
    WORKSPACE, _database, _dispatch_arguments, _messages, _run_row, _store)

CONNECTOR_TITLE = CONNECTOR_RUN_TITLE_PREFIX + "외부 AI 도구 요청: pc_shell"
CHAT_TITLE = "PC: 내려받기 폴더 보여줘"
SECOND_RUN = "chat_pcq_" + "7" * 32


def _stage(connection, *, run_id: str = RUN, title: str = CONNECTOR_TITLE,
           status: str = "pending") -> None:
    connection.execute(
        "INSERT INTO claw_run_history (id,user_id,run_id,channel,action,title,status,"
        "created_at,updated_at,conversation_id,workspace_id) "
        "VALUES (?,?,?,'web','pc_files_query',?,?,'2026-12-01','2026-12-01',?,?)",
        ("rh_" + run_id[-8:], OWNER, run_id, title, status, CONVERSATION, WORKSPACE),
    )
    connection.commit()


def _dispatch_state(connection, dispatch_id: str) -> tuple:
    return tuple(connection.execute(
        "SELECT state, termination FROM oracle_mesh_dispatch WHERE dispatch_id=?",
        (dispatch_id,)).fetchone())


def _claim(store, suffix: str, *, engine_staged: bool, run_id: str = RUN,
           read_only: bool = False) -> tuple[str, str]:
    """Stage one command of the run and hand it to the executor."""

    arguments = _dispatch_arguments("call_" + suffix + "_" + "9" * 16, suffix=suffix,
                                    command="Get-ChildItem -LiteralPath .")
    arguments["run_id"] = run_id
    if not engine_staged:
        # The server staged this command itself, the way a shell call does.
        arguments["tool_call_ref"] = None
    staged = asyncio.run(store.create_oracle_mesh_dispatch(**arguments, read_only=read_only))
    nonce = "nonce-" + suffix
    assert asyncio.run(store.claim_oracle_mesh_dispatch(
        dispatch_id=staged["dispatch_id"],
        nonce_sha256=hashlib.sha256(nonce.encode("utf-8")).hexdigest())) is True
    return staged["dispatch_id"], nonce


class _Request:
    def __init__(self, data, state):
        self.app = SimpleNamespace(state=state)
        raw = json.dumps(data).encode("utf-8")
        self.headers = {
            "content-type": "application/json", "content-length": str(len(raw)),
            routes.ORACLE_MESH_CHANNEL_HEADER: SECRET,
        }
        self._data = raw

    async def body(self):
        return self._data


def _state(history_store):
    return SimpleNamespace(
        oracle_mesh_return_source=routes.build_oracle_mesh_return_source(
            [{"account_ref": ACCOUNT, "device_id": DEVICE, "node_ref": NODE,
              "root_ref": "meshcentral_private_trial",
              "path_relative": "meshcentral-padiem-trial.txt",
              "file_path": "C:/meshcentral-padiem-trial.txt", "command_exec": True}],
            SECRET, routes.EXECUTION_MODE_MESH,
        ),
        control_plane_identity_authority=None,
        history_store=history_store,
    )


def _report(store, dispatch_id: str, nonce: str, text: str = "done\n", **overrides):
    """The executor's result, through the real result route."""

    raw = text.encode("utf-8")
    payload = {
        "dispatch_id": dispatch_id, "nonce": nonce, "node_ref": NODE,
        "termination": "no_exit_code", "exit_code": None, "content_utf8": text,
        "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw),
    }
    payload.update(overrides)
    response = asyncio.run(routes.oracle_mesh_read_result(_Request(payload, _state(store))))
    return response.status_code, json.loads(response.body)


@pytest.fixture
def route(monkeypatch):
    async def verified(request):
        return SimpleNamespace(session_id="session.canonical.owner.1"), None

    async def workspace(request, uid):
        return TENANT_WS

    for module in (routes, mesh_dispatch):
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(module, "_verified_owner_request", verified)
        monkeypatch.setattr(module, "_resolve_memory_workspace", workspace)
    connection = _database()
    try:
        yield connection, _store(connection)
    finally:
        connection.close()


def test_a_shell_command_that_succeeds_ends_its_run(route):
    connection, store = route
    _stage(connection)
    dispatch_id, nonce = _claim(store, "shell", engine_staged=False)

    status, body = _report(store, dispatch_id, nonce)

    assert status == 200 and body["status"] == "completed", body
    assert _dispatch_state(connection, dispatch_id)[0] == "done"
    assert _run_row(connection)["status"] == "completed"
    assert len(_messages(connection)) == 1


def test_a_file_job_that_succeeds_ends_its_run_with_nobody_left_to_read_it(route):
    connection, store = route
    # The engine reached the PC step, then the call handed the job id back.
    _stage(connection, status="running")
    dispatch_id, nonce = _claim(store, "read", engine_staged=True)

    status, body = _report(store, dispatch_id, nonce)

    assert status == 200 and body["appended"] is True, body
    assert _run_row(connection)["status"] == "completed"


def test_a_command_that_fails_ends_its_run_as_failed(route):
    connection, store = route
    _stage(connection)
    dispatch_id, nonce = _claim(store, "shell", engine_staged=False)

    status, body = _report(store, dispatch_id, nonce, "boom\n", termination="exited", exit_code=1)

    assert status == 200 and body["status"] == "failed", body
    assert _dispatch_state(connection, dispatch_id)[0] == "failed"
    assert _run_row(connection)["status"] == "failed"


@pytest.mark.parametrize("termination", ["no_reply", "timed_out"])
def test_a_pc_that_stops_answering_ends_its_run_as_failed(route, termination):
    connection, store = route
    _stage(connection)
    dispatch_id, nonce = _claim(store, "shell", engine_staged=False)

    status, body = _report(store, dispatch_id, nonce, "", termination=termination)

    assert status == 200 and body["status"] == "failed", body
    assert _run_row(connection)["status"] == "failed"


def test_another_lanes_run_is_left_for_its_own_answer(route):
    connection, store = route
    _stage(connection, title=CHAT_TITLE)
    dispatch_id, nonce = _claim(store, "list", engine_staged=True)

    status, body = _report(store, dispatch_id, nonce)

    assert status == 200, body
    # Its lane composes an answer and seals the run with it; a command is not that.
    assert _run_row(connection)["status"] == "running"
    assert asyncio.run(chat_pc_drive._append_lane_answer(
        SimpleNamespace(), store, uid=OWNER, run_id=RUN, content="폴더에 파일이 세 개 있습니다.")) is True
    assert _run_row(connection)["status"] == "completed"
    assert RUN + "_final" in [row["id"] for row in _messages(connection)]


def test_a_run_with_a_command_still_open_is_not_closed_early(route):
    connection, store = route
    _stage(connection)
    # Only a tool-call run may hold a second command; the store refuses it otherwise.
    first, first_nonce = _claim(store, "one", engine_staged=True, read_only=True)
    second, second_nonce = _claim(store, "two", engine_staged=True, read_only=True)

    assert _report(store, first, first_nonce)[0] == 200
    assert _run_row(connection)["status"] == "running"

    assert _report(store, second, second_nonce)[0] == 200
    assert _run_row(connection)["status"] == "completed"


def test_a_later_failure_is_not_hidden_behind_an_earlier_success(route):
    connection, store = route
    _stage(connection)
    first, first_nonce = _claim(store, "one", engine_staged=True, read_only=True)
    second, second_nonce = _claim(store, "two", engine_staged=True, read_only=True)

    assert _report(store, first, first_nonce)[0] == 200
    assert _report(store, second, second_nonce, "boom\n", termination="exited", exit_code=1)[0] == 200

    assert _run_row(connection)["status"] == "failed"


def test_only_a_run_the_connector_staged_is_closed_and_a_closed_run_keeps_what_it_has(route):
    connection, store = route
    _stage(connection)
    _stage(connection, run_id=SECOND_RUN, title=CHAT_TITLE)

    async def scenario():
        with pytest.raises(HistoryError):
            await store.seal_connector_run(user_id=OWNER, run_id=RUN, summary="x", status="running")
        # Another lane's run and another owner's question change nothing.
        for status in ("completed", "failed", "cancelled"):
            assert await store.seal_connector_run(
                user_id=OWNER, run_id=SECOND_RUN, summary=status, status=status) is False
            assert await store.seal_connector_run(
                user_id=OTHER_OWNER, run_id=RUN, summary=status, status=status) is False
        assert _run_row(connection, SECOND_RUN)["status"] == "pending"
        assert _run_row(connection)["status"] == "pending"

        assert await store.seal_connector_run(
            user_id=OWNER, run_id=RUN, summary="cancelled", status="cancelled") is True
        assert _run_row(connection)["status"] == "cancelled"
        assert await store.seal_connector_run(
            user_id=OWNER, run_id=RUN, summary="cancelled", status="cancelled") is False

    asyncio.run(scenario())


def test_a_command_the_server_staged_itself_is_the_only_one_its_run_may_hold(route):
    connection, store = route
    _stage(connection)
    _claim(store, "one", engine_staged=False)

    with pytest.raises(HistoryError):
        _claim(store, "two", engine_staged=False)


def test_a_command_still_open_refuses_the_completed_close(route):
    connection, store = route
    _stage(connection)
    _claim(store, "open", engine_staged=False)

    with pytest.raises(HistoryError):
        asyncio.run(store.seal_connector_run(
            user_id=OWNER, run_id=RUN, summary="completed", status="completed"))
    assert _run_row(connection)["status"] == "pending"


def test_a_completed_run_is_not_rewritten_by_a_later_stop_or_failure(route):
    connection, store = route
    _stage(connection)
    dispatch_id, nonce = _claim(store, "shell", engine_staged=False)
    assert _report(store, dispatch_id, nonce)[0] == 200

    for status in ("failed", "cancelled", "completed"):
        assert asyncio.run(store.seal_connector_run(
            user_id=OWNER, run_id=RUN, summary=status, status=status)) is False
    assert _run_row(connection)["status"] == "completed"


def test_reading_an_ended_job_again_leaves_the_run_and_its_conversation_untouched(route):
    connection, store = route
    _stage(connection)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=store)))
    asyncio.run(shell._settle_job_run(request, uid=OWNER, run_id=RUN, state="failed"))

    def stamps():
        return (
            tuple(connection.execute(
                "SELECT status, updated_at FROM claw_run_history WHERE run_id=?", (RUN,)).fetchone()),
            connection.execute(
                "SELECT updated_at FROM conversations WHERE id=?", (CONVERSATION,)).fetchone()[0],
            len(_messages(connection)),
        )

    first = stamps()
    for state in ("failed", "cancelled", "completed", "skipped"):
        asyncio.run(shell._settle_job_run(request, uid=OWNER, run_id=RUN, state=state))

    assert stamps() == first and first[0][0] == "failed"


@pytest.mark.parametrize("state, expected", [
    ("failed", "failed"), ("skipped", "failed"), ("cancelled", "cancelled")])
def test_a_job_that_ended_with_no_result_closes_its_run_where_it_is_read(route, state, expected):
    connection, store = route
    _stage(connection)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=store)))

    asyncio.run(shell._settle_job_run(request, uid=OWNER, run_id=RUN, state=state))

    assert _run_row(connection)["status"] == expected


class _JobHistory(shell_rig.CommonHistory):
    """The dispatch the queue holds, plus a record of what was closed."""

    def __init__(self):
        super().__init__()
        self.closed = []

    async def seal_connector_run(self, *, user_id, run_id, summary, status):
        self.closed.append((user_id, run_id, status))
        return True


def _job_request():
    history, receipts = _JobHistory(), shell_rig.ReceiptStore()
    receipts.job_id = shell_rig.JOB_ID
    receipts.identity = {"user_id": shell_rig.UID, "device_id": shell_rig.DEVICE,
                         "token_id": shell_rig.TOKEN}
    return shell_rig._request(history, receipts), history, receipts.identity


def test_reading_a_job_closes_the_run_only_once_the_job_has_ended(monkeypatch):
    async def no_output(_request, *, uid, dispatch, run_row):
        return None

    monkeypatch.setattr(shell, "_read_original", no_output)
    request, history, identity = _job_request()
    read = {"job_id": shell_rig.JOB_ID, "offset": 0, "length": 5}

    async def scenario():
        running = await shell._job_snapshot(
            request, identity=identity, subject_id=shell_rig.SUBJECT, **read)
        assert running["status"] == "running" and history.closed == []

        # The PC took the command and never answered; the queue ended it.
        history.state, history.termination = "failed", "no_reply"
        ended = await shell._job_snapshot(
            request, identity=identity, subject_id=shell_rig.SUBJECT, **read)
        assert ended["status"] == "failed"
        assert history.closed == [(shell_rig.UID, shell_rig.RUN_ID, "failed")]

        history.termination = "cancelled"
        stopped = await shell._job_snapshot(
            request, identity=identity, subject_id=shell_rig.SUBJECT, **read)
        assert stopped["status"] == "cancelled"
        assert history.closed[-1] == (shell_rig.UID, shell_rig.RUN_ID, "cancelled")

    asyncio.run(scenario())


def test_work_taken_out_of_the_line_is_closed_as_stopped_and_running_work_is_not():
    request, history, identity = _job_request()

    async def scenario():
        # The PC already has it: the stop is only a request until the PC confirms.
        requested = await shell.execute_pc_shell_stop(
            request, identity=identity, job_id=shell_rig.JOB_ID)
        assert requested["step"] == "requested" and history.closed == []

        history.state, history.termination, history.claimed = "pending", None, False
        removed = await shell.execute_pc_shell_stop(
            request, identity=identity, job_id=shell_rig.JOB_ID)
        assert removed["step"] == "removed_from_line" and removed["stop_confirmed"] is True
        assert history.closed == [(shell_rig.UID, shell_rig.RUN_ID, "cancelled")]

    asyncio.run(scenario())


def test_the_tools_answer_is_kept_when_the_result_closed_the_run_first(route):
    connection, store = route
    _stage(connection, status="running")
    dispatch_id, nonce = _claim(store, "read", engine_staged=True)
    assert _report(store, dispatch_id, nonce)[0] == 200
    assert _run_row(connection)["status"] == "completed"
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    async def settle(result):
        await execution._settle_tool_run(
            request, store, uid=OWNER, run_id=RUN, result=result,
            append_notice=chat_pc_drive._append_lane_notice)

    asyncio.run(settle({"status": "completed", "answer": "파일을 읽었습니다."}))
    asyncio.run(settle({"status": "completed", "answer": "파일을 읽었습니다."}))

    notices = [row for row in _messages(connection) if row["id"] == RUN + "_notice"]
    assert [row["content"] for row in notices] == ["파일을 읽었습니다."]
    assert _run_row(connection)["status"] == "completed"
    # A failure reported after the fact adds nothing to a run that completed.
    asyncio.run(settle({"status": "failed", "answer": "실패했습니다."}))
    assert len(_messages(connection)) == 2
    assert _run_row(connection)["status"] == "completed"


def test_the_tools_answer_closes_a_run_the_result_left_open(route):
    connection, store = route
    # Another lane's title: the result leaves this run running, as before.
    _stage(connection, title=CHAT_TITLE, status="running")
    dispatch_id, nonce = _claim(store, "read", engine_staged=True)
    assert _report(store, dispatch_id, nonce)[0] == 200
    assert _run_row(connection)["status"] == "running"

    asyncio.run(execution._settle_tool_run(
        SimpleNamespace(), store, uid=OWNER, run_id=RUN,
        result={"status": "completed", "answer": "파일을 읽었습니다."},
        append_notice=chat_pc_drive._append_lane_notice))

    assert _run_row(connection)["status"] == "completed"
    assert [row["content"] for row in _messages(connection) if row["id"] == RUN + "_notice"] == [
        "파일을 읽었습니다."]


def test_a_run_the_engine_never_took_ends_as_failed(monkeypatch):
    request, _transport, history, calls = gateway_rig.harness(monkeypatch)

    async def unreachable(self, **_arguments):
        raise B62OrchestrationError("engine_unavailable", "PC 도구를 지금 쓸 수 없습니다.",
                                    status_code=503)

    monkeypatch.setattr(B62EngineOrchestrationBridge, "start", unreachable)

    with pytest.raises(execution.ChatPCDriveError):
        asyncio.run(execution.execute_mcp_pc_tool(
            request, gateway_rig.PRINCIPAL, "pc_read", {"path": "notes.txt"}))

    assert len(history.runs) == 1
    notices = [arguments for name, arguments in calls if name == "notice"]
    assert [(item["run_id"], item["status"], item["content"]) for item in notices] == [
        (history.runs[0]["run_id"], "failed", "PC 도구를 지금 쓸 수 없습니다.")]


JOB = "dsp_" + "b" * 32
JOB_RUN = "chat_pcq_" + "e" * 32


class _HandedBackJob(gateway_rig.History):
    async def get_pc_output_dispatch_for_owner(self, *, user_id, dispatch_id):
        return {"dispatch_id": JOB, "user_id": gateway_rig.UID, "device_id": gateway_rig.DEVICE,
                "kind": "read", "run_id": JOB_RUN, "tool_request_ref": JOB_RUN + ":read_file:digest"}

    async def get_claw_run(self, user_id, run_id):
        return {"run_id": run_id, "conversation_id": CONVERSATION}


class _Receipts:
    async def job_receipt_tool(self, *, identity, job_id):
        return "pc_read"

    async def owns_job_receipt(self, *, identity, job_id):
        return True


@pytest.mark.parametrize("answer, closed", [
    ({"status": "completed", "answer": "파일을 읽었습니다."}, [(JOB_RUN, "completed", "파일을 읽었습니다.")]),
    ({"status": "failed", "answer": "파일을 읽지 못했습니다."}, [(JOB_RUN, "failed", "파일을 읽지 못했습니다.")]),
    ({"status": "running", "job_id": JOB, "answer": "아직 실행 중입니다."}, []),
])
def test_coming_back_for_a_job_closes_its_run_once_the_job_has_ended(monkeypatch, answer, closed):
    request, transport, _history, calls = gateway_rig.harness(monkeypatch)
    request.app.state.history_store = _HandedBackJob()
    request.app.state.mcp_gateway_store = _Receipts()

    async def reply(**_arguments):
        from padiem_ai_engine_client import EngineTransportResponse
        return EngineTransportResponse(status=200, headers={}, body=json.dumps({
            "ok": True, "orchestration": {
                "events": [{"event_id": "event_fixture", "run_id": "run_fixture",
                            "trace_id": "trace_fixture", "app_id": "padiem-chat",
                            "kind": "run_completed", "sequence": 1}],
                "execution": {"answer": json.dumps(answer)}}}).encode())

    monkeypatch.setattr(transport, "request", reply)

    result = asyncio.run(execution._resume_pc_files(
        request, uid=gateway_rig.UID, subject_id="sub_" + "a" * 32, device_id=gateway_rig.DEVICE,
        token_id=gateway_rig.PRINCIPAL["token_id"], tool_name="pc_read", scope="files",
        tool_id="claw.pc.read_file", job_id=JOB,
        plan_builder=chat_pc_drive.chat_pc_plan_for_tool,
        plan_arguments=chat_pc_drive._tool_arguments_for_plan,
    ))

    assert result["status"] == answer["status"], result
    notices = [arguments for name, arguments in calls if name == "notice"]
    assert [(item["run_id"], item["status"], item["content"]) for item in notices] == closed
