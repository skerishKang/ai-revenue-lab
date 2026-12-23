"""#10261 PC save/browser honesty, outcomes, dispatch verdict and grade propagation.

Synthetic identifiers only; no provider call, PC, or queue service is reached.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from types import SimpleNamespace

import pytest

from app import chat_pc_drive as lane
from app import orchestration_routes as routes
from app.b14_client import ChatStreamEvent, ChatToolCall
from app.chat_attachment_pc_paths import _pick_attachment_path
from app.chat_attachment_pc_save import (
    ATTACHMENT_SAVE_NEED_CLARIFY,
    attachment_pc_save_request,
    attachment_save_kind,
    maybe_pc_save_response,
    run_chat_attachment_pc_save,
)
from app.chat_pc_turn_state import orchestration_turn_status
from app.pc_dispatch_wait_window import pc_wait_text
from app.model_first import pc_tools_for_context
from app.orchestration_bridge import (
    B62EngineOrchestrationBridge, B62OrchestrationError, OrchestrationSnapshot,
)
from padiem_ai_core.conversation_bounds import ConversationTurnOptions

OWNER = "usr_" + "a" * 32
SUBJECT = "sub_" + "a" * 32
WORKSPACE = "ws_" + "a" * 32
DEVICE = "dev_" + "a" * 32
CONVERSATION = "chat_" + "b" * 32
WRITE_PLAN = lane.build_chat_pc_files_write_agent_plan()
BROWSER_PLAN = lane.build_chat_pc_browser_agent_plan()
READ_PLAN = lane.build_chat_pc_files_agent_plan()


class _History:
    def __init__(self, *, dispatches=None, open_state=None, done=True, run_status="running"):
        self.dispatches = list(dispatches) if dispatches is not None else []
        self.open_state = open_state or {
            "pending_dispatch_id": None, "failed_dispatch_id": None,
        }
        self.done = done
        self.run_status = run_status
        self.messages: list[dict] = []
        self.status_updates: list[tuple[str, str]] = []
        self.runs: dict[str, dict] = {}
        self.conversation_messages = [
            {"role": "user", "content": "첨부한 파일을 PC 문서에 저장해줘"},
            {"role": "assistant", "content": "`문서/report.txt`에 첨부를 저장할까요? 저장하려면 '네'라고 답해 주세요."},
        ]
        self.has_dispatch_reader = True

    async def record_chat_pc_drive_run(self, **fields):
        run_id = fields["run_id"]
        self.runs[run_id] = {
            "run_id": run_id, "conversation_id": CONVERSATION,
            "result_summary": None, "action": fields.get("action", "pc_files_query"),
            "title": fields.get("title_prefix", "") + fields.get("user_text", ""),
            "status": "pending", "created_at": "2026-12-23T00:00:00Z",
            "session": {"conversation_id": CONVERSATION},
        }
        return CONVERSATION

    async def record_claw_run(self, **fields):
        run_id = fields["run_id"]
        row = self.runs.setdefault(run_id, {"run_id": run_id})
        row.update({
            "action": fields.get("action"), "status": fields.get("status"),
            "result_summary": fields.get("result_summary"),
            "title": fields.get("title"), "conversation_id": fields.get("conversation_id"),
            "created_at": row.get("created_at", "2026-12-23T00:00:00Z"),
            "session": {"conversation_id": fields.get("conversation_id") or CONVERSATION},
        })
        return None

    async def get_claw_run(self, user_id, run_id):
        row = self.runs.get(run_id)
        if row is not None:
            return dict(row)
        return {
            "run_id": run_id, "conversation_id": CONVERSATION,
            "result_summary": "ok", "action": "pc_files_query",
            "status": self.run_status,
        }

    async def list_recent_claw_runs(self, user_id, limit=None):
        rows = list(self.runs.values())
        rows.sort(key=lambda row: row.get("created_at", ""), reverse=True)
        return [dict(row) for row in rows[: limit or len(rows)]]

    async def consume_pc_command_confirmation(self, user_id, run_id, action="pc_command"):
        row = self.runs.get(run_id)
        if (row is None or row.get("action") != action
                or row.get("status") != "waiting_approval"):
            return False
        row["status"] = "cancelled"
        return True

    async def get_conversation(self, user_id, conversation_id, *, product_scope=None):
        return {"id": conversation_id, "messages": list(self.conversation_messages)}

    async def append_local_task_result(self, **fields):
        self.messages.append({"kind": "result", **fields})
        return True

    async def append_step_result_message(self, **fields):
        self.messages.append({"kind": "step", **fields})
        return True

    async def seal_run_terminal(self, **fields):
        self.messages.append({"kind": "seal", **fields})
        return True

    async def update_claw_run_status(self, user_id, run_id, status):
        self.status_updates.append((run_id, status))
        row = self.runs.get(run_id)
        if row is not None:
            row["status"] = status
        self.run_status = status
        return True

    async def get_oracle_mesh_run_dispatches(self, *, user_id, run_id):
        if not self.has_dispatch_reader:
            raise AttributeError("get_oracle_mesh_run_dispatches")
        return [dict(row) for row in self.dispatches]

    async def get_oracle_mesh_run_open_state(self, *, user_id, run_id):
        state = dict(self.open_state)
        state["dispatches"] = [dict(row) for row in self.dispatches]
        return state

    async def get_oracle_mesh_run_correlation(self, *, user_id, run_id):
        return {"dispatch_id": "dsp_" + "1" * 32} if self.done else None


class _Bridge(B62EngineOrchestrationBridge):
    def __init__(self, *, result=None, error=None, pc_outcome=None):
        super().__init__(client=object(), store=object())
        self.ready = True
        self.result = result
        self.error = error
        self.pc_outcome = pc_outcome
        self.fields: dict | None = None
        self.engine_request: dict | None = None

    async def start(self, **fields):
        self.fields = fields
        self.engine_request = B62EngineOrchestrationBridge.build_engine_request(
            user_id=fields["user_id"],
            messages=fields["messages"],
            skill=fields["skill"],
            model_id=fields["model_id"],
            conversation_id=fields["conversation_id"],
            additional_system_context=fields.get("additional_system_context"),
            subject_id=fields.get("subject_id"),
            agent_plan=fields.get("agent_plan"),
            tool_arguments=fields.get("tool_arguments"),
            session_id=fields.get("session_id"),
            conversation_options=fields.get("conversation_options"),
        )
        if self.error is not None:
            raise self.error
        result = self.result
        if result is None:
            result = SimpleNamespace(answer="PC에 저장했어요.", orchestration={})
        if self.pc_outcome is not None:
            result.orchestration = {**dict(result.orchestration), "pc_outcome": self.pc_outcome}
        return result


def _request(bridge, *, grade: str | None = None, history=None):
    state = SimpleNamespace()
    if grade is not None:
        state.conversation_model_plan = SimpleNamespace(
            wire=ConversationTurnOptions(grade, grade == "admin", 4, "default", None),
        )
    return SimpleNamespace(
        state=state,
        app=SimpleNamespace(state=SimpleNamespace(
            orchestration_bridge=bridge, pc_delegation_store=None,
            history_store=history,
        )),
    )


def _run_lane(monkeypatch, *, plan, bridge, history, grade=None, tool="files_write"):
    monkeypatch.setattr(lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(lane, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "_resolve_chat_owner", lambda request, uid: _owner())
    request = _request(bridge, grade=grade, history=history)
    return asyncio.run(lane._execute_chat_pc_files_lane(
        request, store=history, uid=OWNER, subject_id=SUBJECT,
        workspace_id=WORKSPACE, user_text="PC에 메모.txt 저장해줘",
        skill=SimpleNamespace(id="auto"), model_id="example-a/alpha",
        conversation_id=CONVERSATION, device_id=DEVICE,
        additional_system_context="", agent_plan=plan,
        result_wait_seconds=30.0,
    ))


async def _owner():
    return SimpleNamespace(session_id="sess"), SUBJECT, WORKSPACE


def _write_row(*, state="done", exit_code=0, ref=None, read_only=0):
    return {
        "dispatch_id": "dsp_" + "1" * 32, "state": state,
        "exit_code": exit_code, "kind": "command",
        "tool_request_ref": ref or "chat_pcq_x:write_file:abc",
        "read_only": read_only, "created_at": "2026-12-23T00:00:00Z",
    }


@pytest.mark.parametrize("tool,plan,required", [
    ("files_write", WRITE_PLAN, "write"),
    ("browser", BROWSER_PLAN, "browser"),
    ("files", READ_PLAN, None),
])
def test_required_action_is_derived_from_the_closed_plan(tool, plan, required):
    assert lane._pc_required_action(plan) == required


def test_no_dispatch_or_failed_write_is_a_failure(monkeypatch):
    for history in (
        _History(dispatches=[], done=False),
        _History(dispatches=[_write_row(state="failed", exit_code=1)], done=False),
    ):
        bridge = _Bridge(result=SimpleNamespace(
            answer="저장하도록 요청을 처리했습니다", orchestration={},
        ), pc_outcome="completed")
        outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
        answer, saved = outcome
        assert saved == CONVERSATION
        assert outcome.failed is True and outcome.error_code == lane.PC_WORK_FAILED_CODE
        assert "했습니다" not in answer and "요청 범위와 허용 권한" not in answer
        assert history.status_updates and history.status_updates[-1][1] == "failed"


def test_pending_dispatch_is_in_progress_not_failure(monkeypatch):
    history = _History(dispatches=[_write_row(state="pending", exit_code=None)])
    bridge = _Bridge(result=SimpleNamespace(answer="저장한 파일: notes.txt", orchestration={}),
                     pc_outcome="completed")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is False
    assert outcome.turn_status == "in_progress"
    assert outcome[0] == pc_wait_text("waiting", _request(bridge))
    assert all(status != "failed" for _run, status in history.status_updates)


def test_retry_after_failed_attempt_then_success_is_completed(monkeypatch):
    history = _History(dispatches=[
        _write_row(state="failed", exit_code=1, ref="chat_pcq_x:write_file:first"),
        _write_row(state="done", exit_code=0, ref="chat_pcq_x:write_file:second"),
    ])
    bridge = _Bridge(result=SimpleNamespace(
        answer="저장한 파일: docs/notes.txt (5바이트, 다시 읽어 확인했어요).",
        orchestration={},
    ), pc_outcome="completed")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is False
    assert outcome.turn_status == "complete"
    assert "docs/notes.txt" in outcome[0]
    assert all(status != "failed" for _run, status in history.status_updates)


def test_last_write_failure_wins_even_after_an_earlier_success(monkeypatch):
    history = _History(dispatches=[
        _write_row(state="done", exit_code=0, ref="chat_pcq_x:write_file:first"),
        _write_row(state="failed", exit_code=1, ref="chat_pcq_x:write_file:second"),
    ])
    bridge = _Bridge(result=SimpleNamespace(answer="저장했습니다", orchestration={}),
                     pc_outcome="completed")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is True
    assert outcome.turn_status == "failed"
    assert "했습니다" not in outcome[0]


def test_helper_job_done_row_without_file_ref_is_success(monkeypatch):
    history = _History(dispatches=[{
        "dispatch_id": "dsp_" + "4" * 32, "state": "done", "exit_code": 0,
        "kind": "command", "tool_request_ref": "oracle_mesh_tool_helper_1",
        "read_only": 0, "created_at": "2026-12-23T00:00:00Z",
    }])
    bridge = _Bridge(result=SimpleNamespace(
        answer="저장한 파일: docs/notes.txt (5바이트, 다시 읽어 확인했어요).",
        orchestration={},
    ), pc_outcome="completed")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is False and outcome.turn_status == "complete"


def test_confirmation_question_is_preserved_and_not_recorded_as_failure(monkeypatch):
    history = _History(dispatches=[])
    bridge = _Bridge(result=SimpleNamespace(
        answer="`docs/notes.txt` 파일을 저장할까요?", orchestration={},
    ), pc_outcome="needs_confirmation")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is False
    assert outcome.turn_status == "needs_confirmation"
    assert outcome[0] == "`docs/notes.txt` 파일을 저장할까요?"
    assert all(status != "failed" for _run, status in history.status_updates)
    assert any("파일을 저장할까요?" in item.get("content", "") for item in history.messages)


def test_info_question_is_preserved_and_not_recorded_as_failure(monkeypatch):
    history = _History(dispatches=[])
    bridge = _Bridge(result=SimpleNamespace(
        answer="어느 폴더에 저장할까요?", orchestration={},
    ), pc_outcome="needs_info")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is False
    assert outcome.turn_status == "needs_confirmation"
    assert outcome[0] == "어느 폴더에 저장할까요?"
    assert all(status != "failed" for _run, status in history.status_updates)


def test_verdict_uses_structured_outcome_not_answer_text(monkeypatch):
    history = _History(dispatches=[_write_row(state="done", exit_code=0)])
    bridge = _Bridge(result=SimpleNamespace(
        answer="저장하지 못했어요", orchestration={},
    ), pc_outcome="completed")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is False and outcome.turn_status == "complete"

    history = _History(dispatches=[_write_row(state="done", exit_code=0)])
    bridge = _Bridge(result=SimpleNamespace(
        answer="저장했습니다", orchestration={},
    ), pc_outcome="failed")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is True and outcome.turn_status == "failed"
    assert "저장했습니다" not in outcome[0]


def test_forbidden_outcome_keeps_the_easy_reason(monkeypatch):
    history = _History(dispatches=[])
    bridge = _Bridge(result=SimpleNamespace(
        answer="허용된 폴더 밖이라 저장할 권한이 없어요. 허용된 폴더를 확인해 주세요.",
        orchestration={},
    ), pc_outcome="forbidden")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is True
    assert "권한이 없어요" in outcome[0]
    assert history.status_updates[-1][1] == "failed"


def test_failed_outcome_shows_the_closed_reason_not_the_model_text(monkeypatch):
    history = _History(dispatches=[])
    bridge = _Bridge(result=SimpleNamespace(
        answer="저장했습니다", orchestration={"pc_failure_reason": "path_not_found"},
    ), pc_outcome="failed")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is True
    assert outcome[0].startswith("그 경로를 찾지 못했어요.")
    assert "권한" not in outcome[0] and "저장했습니다" not in outcome[0]


def test_engine_work_failure_is_a_saved_failure_not_a_model_claim(monkeypatch):
    history = _History()
    bridge = _Bridge(error=B62OrchestrationError(
        lane.PC_WORK_FAILED_CODE, "PC work was not verified.", status_code=400,
    ))
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is True
    assert outcome[0] == lane.PC_WORK_FAILED_TEXTS["write"]
    assert "했습니다" not in outcome[0]
    assert history.status_updates[-1][1] == "failed"


def test_verified_dispatch_keeps_the_server_answer(monkeypatch):
    history = _History(dispatches=[_write_row(state="done", exit_code=0)])
    bridge = _Bridge(result=SimpleNamespace(
        answer="저장한 파일: C:/Docs/notes.txt (5바이트, 다시 읽어 확인했어요).",
        orchestration={},
    ), pc_outcome="completed")
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is False
    assert "notes.txt" in outcome[0] and "5바이트" in outcome[0]
    assert all(status != "failed" for _run, status in history.status_updates)


@pytest.mark.parametrize("grade", ["free", "plus", "pro", "max", "admin"])
def test_pc_step_request_carries_the_server_verified_product_tier(monkeypatch, grade):
    history = _History(dispatches=[_write_row(state="done", exit_code=0)])
    bridge = _Bridge(result=SimpleNamespace(answer="ok", orchestration={}), pc_outcome="completed")
    _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history, grade=grade)
    assert bridge.engine_request is not None
    policy = bridge.engine_request["agent"]["model_policy"]
    assert policy["product_tier"] == grade
    assert policy["conversation_options"]["grade"] == grade


def test_retry_keeps_the_same_verified_grade(monkeypatch):
    history = _History(dispatches=[_write_row(state="done", exit_code=0)])
    bridge = _Bridge(result=SimpleNamespace(answer="ok", orchestration={}), pc_outcome="completed")
    request = _request(bridge, grade="max", history=history)
    monkeypatch.setattr(lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(lane, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "_resolve_chat_owner", lambda request, uid: _owner())
    for _ in range(2):
        asyncio.run(lane._execute_chat_pc_files_lane(
            request, store=history, uid=OWNER, subject_id=SUBJECT,
            workspace_id=WORKSPACE, user_text="PC에 메모.txt 저장해줘",
            skill=SimpleNamespace(id="auto"), model_id="example-a/alpha",
            conversation_id=CONVERSATION, device_id=DEVICE,
            additional_system_context="", agent_plan=WRITE_PLAN,
            result_wait_seconds=30.0,
        ))
    assert bridge.engine_request["agent"]["model_policy"]["product_tier"] == "max"


def test_approval_resume_keeps_the_stored_product_tier():
    options = ConversationTurnOptions("pro", False, 4, "default", None)
    built = B62EngineOrchestrationBridge.build_engine_request(
        user_id=OWNER, messages=({"role": "user", "content": "PC에 저장해줘"},),
        skill=SimpleNamespace(id="auto"), model_id="example-a/alpha",
        conversation_id=CONVERSATION, agent_plan=WRITE_PLAN,
        conversation_options=options,
    )
    assert built["agent"]["model_policy"]["product_tier"] == "pro"

    class Client:
        def __init__(self):
            self.resume_request = None

        async def resume_orchestration(self, request):
            self.resume_request = request
            return {
                "events": [{
                    "event_id": "evt_1", "run_id": "run_1", "trace_id": "tr_1",
                    "app_id": "padiem-chat", "kind": "run_completed",
                    "sequence": 1, "message": "done", "metadata": {},
                }],
                "execution": {"answer": "ok", "route": {}, "metadata": {
                    "trace_id": "tr_1", "app_id": "padiem-chat",
                    "agent_id": "auto", "status": "completed",
                }},
                "approval_pause": None,
                "continuation_ref": None,
            }

    class Store:
        async def load_active(self, *, user_id, continuation_ref):
            return OrchestrationSnapshot(
                continuation_ref=continuation_ref, user_id=user_id,
                pause_id="pause_1", engine_request=built, user_text="PC에 저장해줘",
                conversation_id=CONVERSATION,
                expires_at="2099-01-01T00:00:00+00:00", state="active",
            )

        async def record_decision(self, **fields):
            return None

        async def set_state(self, **fields):
            return None

    client = Client()
    bridge = B62EngineOrchestrationBridge(client=client, store=Store())
    asyncio.run(bridge.resume(
        user_id=OWNER, continuation_ref="cont_12345678", pause_id="pause_1",
        outcome="approved",
    ))
    assert client.resume_request["agent"]["model_policy"]["product_tier"] == "pro"


@pytest.mark.parametrize("outcome,reason,turn", [
    ("failed", "path_not_found", "failed"),
    ("needs_info", None, "needs_confirmation"),
    ("completed", None, "complete"),
])
def test_resume_response_keeps_pc_outcome_through_chat_projection(outcome, reason, turn):
    class Client:
        async def resume_orchestration(self, request):
            body = {
                "events": [{
                    "event_id": "evt_1", "run_id": "run_1", "trace_id": "tr_1",
                    "app_id": "padiem-chat", "kind": "run_completed",
                    "sequence": 1, "message": "done", "metadata": {},
                }],
                "execution": {"answer": "resumed", "route": {}, "metadata": {
                    "trace_id": "tr_1", "app_id": "padiem-chat",
                    "agent_id": "auto", "status": "completed",
                }},
                "approval_pause": None, "continuation_ref": None,
                "pc_outcome": outcome,
            }
            if reason is not None:
                body["pc_failure_reason"] = reason
            return body

    class Store:
        async def load_active(self, *, user_id, continuation_ref):
            return OrchestrationSnapshot(
                continuation_ref=continuation_ref, user_id=user_id,
                pause_id="pause_resume", engine_request={"agent": {}},
                user_text="PC에 저장해줘", conversation_id=CONVERSATION,
                expires_at="2099-01-01T00:00:00+00:00", state="active",
            )

        async def record_decision(self, **fields):
            return None

        async def set_state(self, **fields):
            return None

    bridge = B62EngineOrchestrationBridge(client=Client(), store=Store())
    result = asyncio.run(bridge.resume(
        user_id=OWNER, continuation_ref="cont_12345678", pause_id="pause_resume",
        outcome="approved",
    ))
    assert result.orchestration["pc_outcome"] == outcome
    if reason is not None:
        assert result.orchestration["pc_failure_reason"] == reason
    assert orchestration_turn_status(result.orchestration, result.answer) == turn


def test_attachment_intent_classification_and_path_choice():
    assert attachment_save_kind("첨부를 바탕화면에 저장해줘", {}) == "original"
    assert attachment_pc_save_request("첨부를 바탕화면에 저장해줘", {}) is True
    assert attachment_save_kind("이 파일 요약해서 바탕화면에 저장해 줘", {}) == "transform"
    assert attachment_pc_save_request("이 파일 요약해서 바탕화면에 저장해 줘", {}) is False
    assert attachment_save_kind("번역해서 폴더에 저장해줘", {}) == "transform"
    assert attachment_pc_save_request("번역해서 폴더에 저장해줘", {}) is False
    assert attachment_save_kind("원본 그대로 요약해서 PC에 저장해줘", {}) == "clarify"
    assert attachment_pc_save_request("첨부 파일을 표로 작성해줘", {}) is False
    roots = [
        {"label": "문서", "path": "D:/문서"},
        {"label": "바탕화면", "path": "C:/Users/owner/Desktop"},
    ]
    assert _pick_attachment_path(roots, "PC 바탕화면에 저장해줘", "report.pdf") == "바탕화면/report.pdf"
    assert _pick_attachment_path(roots, "'문서/월간.txt'에 저장해줘", "report.pdf") == "문서/월간.txt"
    assert _pick_attachment_path([{"label": "문서", "path": "D:/문서"}], "PC에 저장해줘", "report.pdf") == "report.pdf"


def _attachment_save_setup(monkeypatch, history, *, account_ok=True, two_attachments=False):
    import app.chat_attachment_pc_save as save_mod
    import app.mcp_pc_attachment as mcp_att

    calls = []
    rows_by_job: dict[str, tuple[dict, dict]] = {}
    account_results = {"default": account_ok}

    def make_data(text: str) -> bytes:
        return text.encode("utf-8")

    async def owner(request, uid):
        return SimpleNamespace(session_id="sess"), SUBJECT, WORKSPACE

    async def context(request, **kwargs):
        return {
            "subject_id": SUBJECT, "workspace_id": WORKSPACE,
            "pc_tools": {"device_id": DEVICE, "allowed_scopes": ["files_write"]},
        }

    async def roots(request, **kwargs):
        return [{"label": "문서", "path": "D:/문서"}], {"node_ref": "node//alpha"}

    async def target(request, **kwargs):
        path = kwargs.get("path", "report.txt")
        relative = path.split("/")[-1]
        return {
            "root": "D:/문서", "relative": relative,
            "target_path": "D:/문서/" + relative,
            "target": {"node_ref": "node//alpha"},
        }, None

    async def queue(request, **kwargs):
        calls.append(kwargs)
        job_id = "dsp_" + f"{len(calls):032x}"
        rows_by_job[job_id] = (kwargs["loaded"], kwargs["target"])
        history.runs.setdefault(kwargs["run_id"], {"run_id": kwargs["run_id"]})
        history.runs[kwargs["run_id"]]["conversation_id"] = CONVERSATION
        return {"dispatch_id": job_id, "chunks": 1}, None

    async def dispatch(request, **kwargs):
        calls.append(kwargs)
        job_id = "dsp_" + f"{len(calls):032x}"
        return {
            "dispatch_id": job_id, "device_id": DEVICE,
            "expires_at": "2099-01-01T00:00:00Z",
        }, None

    async def dispatch_output(request, *, uid, private_row):
        loaded, target_meta = rows_by_job[private_row["dispatch_id"]]
        ok = account_results["default"]
        if not target_meta["relative"].startswith("report") and two_attachments:
            ok = True
        account = {
            "ok": ok, "op": "write", "target": target_meta["target_path"],
            "bytes": loaded["size"],
            "verification": {
                "status": "observed", "target_sha256": loaded["sha256"],
                "target_bytes": loaded["size"],
            } if ok else {"status": "unavailable"},
        }
        raw = json.dumps(account, ensure_ascii=False).encode("utf-8")
        line = "PADIEM_PC_ACCOUNT=" + base64.b64encode(raw).decode("ascii")
        return line, {"conversation_id": CONVERSATION}

    async def load_attachment(request, uid, attachment):
        name = getattr(attachment, "name", "report.txt")
        text = getattr(attachment, "text_value", "hello")
        data = make_data(text)
        return {
            "name": name, "media_type": "text/plain", "body": data,
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "attachment_id": "file_" + hashlib.md5(name.encode()).hexdigest(),
        }

    def done_row(**kwargs):
        async def _row():
            return {
                "dispatch_id": kwargs["dispatch_id"], "state": "done",
                "run_id": "run", "device_id": DEVICE, "kind": "command",
            }
        return _row()

    history.get_pc_output_dispatch_for_owner = lambda **kwargs: done_row(**kwargs)
    monkeypatch.setattr(save_mod, "_resolve_chat_owner", owner)
    monkeypatch.setattr(save_mod, "resolve_chat_pc_stream_context", context)
    monkeypatch.setattr(save_mod, "_resolve_roots", roots)
    monkeypatch.setattr(save_mod, "_load_save_attachment", load_attachment)
    monkeypatch.setattr(mcp_att, "_resolve_target", target)
    monkeypatch.setattr(save_mod, "queue_attachment_commands", queue)
    monkeypatch.setattr(mcp_att, "_dispatch_output", dispatch_output)
    return save_mod, mcp_att, calls, account_results, rows_by_job


def _attach_request(history):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=history)))


def test_admin_attachment_save_does_not_ask(monkeypatch):
    history = _History()
    save_mod, mcp_att, calls, _account_results, _rows = _attachment_save_setup(monkeypatch, history)

    async def _confirm_false(request, uid):
        return False

    monkeypatch.setattr(mcp_att, "_write_confirmation_required", _confirm_false)
    attachment = SimpleNamespace(name="report.txt", text_value="hello", text="hello")
    payload = asyncio.run(run_chat_attachment_pc_save(
        _attach_request(history), store=history, uid=OWNER, raw={},
        user_text="첨부를 바탕화면에 저장해줘", attachments=[attachment],
        conversation_id=CONVERSATION, wait_seconds=5.0,
    ))
    assert payload["turn_status"] == "complete"
    assert "D:/문서/report.txt" in payload["answer"]
    assert "5바이트" in payload["answer"]
    assert "했습니다" not in payload["answer"]
    assert len(calls) == 1


def test_attachment_save_failure_names_the_failed_attachment(monkeypatch):
    history = _History()
    save_mod, mcp_att, calls, _account_results, _rows = _attachment_save_setup(
        monkeypatch, history, account_ok=False,
    )

    async def _confirm_false(request, uid):
        return False

    monkeypatch.setattr(mcp_att, "_write_confirmation_required", _confirm_false)
    attachment = SimpleNamespace(name="report.txt", text_value="hello", text="hello")
    payload = asyncio.run(run_chat_attachment_pc_save(
        _attach_request(history), store=history, uid=OWNER, raw={},
        user_text="첨부를 바탕화면에 저장해줘", attachments=[attachment],
        conversation_id=CONVERSATION, wait_seconds=5.0,
    ))
    assert payload["turn_status"] == "failed"
    assert "report.txt" in payload["answer"]
    assert "했습니다" not in payload["answer"]
    assert payload["failed_attachment_names"] == ["report.txt"]


def test_two_attachments_both_save_and_report_paths(monkeypatch):
    history = _History()
    save_mod, mcp_att, calls, _account_results, _rows = _attachment_save_setup(
        monkeypatch, history, two_attachments=True,
    )

    async def _confirm_false(request, uid):
        return False

    monkeypatch.setattr(mcp_att, "_write_confirmation_required", _confirm_false)
    attachments = [
        SimpleNamespace(name="report.txt", text_value="hello", text="hello"),
        SimpleNamespace(name="notes.txt", text_value="world", text="world"),
    ]
    payload = asyncio.run(run_chat_attachment_pc_save(
        _attach_request(history), store=history, uid=OWNER, raw={},
        user_text="첨부를 바탕화면에 저장해줘", attachments=attachments,
        conversation_id=CONVERSATION, wait_seconds=5.0,
    ))
    assert payload["turn_status"] == "complete"
    assert "D:/문서/report.txt" in payload["answer"]
    assert "D:/문서/notes.txt" in payload["answer"]
    assert len(calls) == 2
    assert len(history.runs) == 2


def test_attachment_save_timeout_stays_in_progress(monkeypatch):
    history = _History()
    save_mod, mcp_att, calls, _account_results, _rows = _attachment_save_setup(monkeypatch, history)

    async def _confirm_false(request, uid):
        return False

    async def pending_row(**kwargs):
        return {
            "dispatch_id": kwargs["dispatch_id"], "state": "pending",
            "run_id": "run", "device_id": DEVICE, "kind": "command",
        }

    monkeypatch.setattr(mcp_att, "_write_confirmation_required", _confirm_false)
    history.get_pc_output_dispatch_for_owner = pending_row
    attachment = SimpleNamespace(name="report.txt", text_value="hello", text="hello")
    payload = asyncio.run(run_chat_attachment_pc_save(
        _attach_request(history), store=history, uid=OWNER, raw={},
        user_text="첨부를 바탕화면에 저장해줘", attachments=[attachment],
        conversation_id=CONVERSATION, wait_seconds=0.01,
    ))
    assert payload["turn_status"] == "in_progress"
    assert pc_wait_text("waiting") in payload["answer"]
    assert all(status != "failed" for _run, status in history.status_updates)


def test_maybe_pc_save_response_does_not_take_transform_or_clarify_as_original(monkeypatch):
    history = _History()
    saved = []

    async def fake_save(*args, **kwargs):
        saved.append(kwargs)
        return {"answer": "ok", "turn_status": "complete"}

    import app.chat_attachment_pc_save as save_mod
    monkeypatch.setattr(save_mod, "run_chat_attachment_pc_save", fake_save)
    request = _attach_request(history)
    for text in ("이 파일 요약해서 바탕화면에 저장해 줘", "번역해서 폴더에 저장해줘"):
        assert asyncio.run(maybe_pc_save_response(
            request, store=history, uid=OWNER, raw={}, user_text=text,
            attachments=[object()], conversation_id=CONVERSATION, history_use=None,
        )) is None
    assert saved == []

    clarify = asyncio.run(maybe_pc_save_response(
        request, store=history, uid=OWNER, raw={},
        user_text="원본 그대로 요약해서 PC에 저장해줘",
        attachments=[object()], conversation_id=CONVERSATION, history_use=None,
    ))
    assert clarify is not None
    assert ATTACHMENT_SAVE_NEED_CLARIFY in clarify.body.decode("utf-8")
    assert "needs_confirmation" in clarify.body.decode("utf-8")
    assert saved == []


class _B14:
    def __init__(self, events):
        self._events = list(events)

    def stream_text_auto(self, messages, *, skill=None, additional_system_context=None, tools=(), tool_choice=None):
        events = list(self._events)

        class _Stream:
            def __aiter__(self):
                return self

            async def __anext__(self):
                if not events:
                    raise StopAsyncIteration
                return events.pop(0)

            async def aclose(self):
                return None

        return _Stream()


def test_model_first_ndjson_failure_card_and_done_status_agree(monkeypatch):
    import app.pc_work_context as pc_context_module

    async def _context(request, *, uid, requested_device_id=None, user_text=None):
        return {
            "pc_tools": {"device_id": DEVICE, "allowed_scopes": ["files_write"]},
            "subject_id": SUBJECT, "workspace_id": WORKSPACE,
        }

    async def _supported(request, model_id):
        return True

    async def _no_pc_text(request, *, owner_id):
        return None

    async def _failed_lane(request, **kwargs):
        return lane.ChatPCLaneOutcome(
            lane.PC_WORK_FAILED_TEXTS["write"], "chat_saved",
            failed=True, error_code=lane.PC_WORK_FAILED_CODE,
            turn_status="failed",
        )

    monkeypatch.setattr(routes, "_bridge", lambda request: SimpleNamespace(ready=True))
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "resolve_chat_pc_stream_context", _context)
    monkeypatch.setattr(lane, "chat_pc_route_declares_tools", _supported)
    monkeypatch.setattr(lane, "execute_chat_pc_drive_lane", _failed_lane)
    monkeypatch.setattr(pc_context_module, "build_pc_work_context_text", _no_pc_text)

    from starlette.requests import Request
    req = Request({
        "type": "http", "method": "POST", "path": "/api/orchestration",
        "headers": [
            (b"content-type", b"application/json"),
            (b"accept", b"application/x-ndjson"),
        ],
    })
    req.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        orchestration_bridge=SimpleNamespace(ready=True),
        orchestration_stream_enabled=True,
        model_first_enabled=True,
        history_store=SimpleNamespace(),
        usage_gate_enforced=False,
        usage_gate=None,
        b14_client=_B14([ChatStreamEvent(
            tool_call=ChatToolCall(id="tc1", name="files_write", arguments={}),
        )]),
        auto_grounding=None,
        settings=SimpleNamespace(runtime_mode="mock"),
    ))
    req._body = json.dumps({
        "messages": [{"role": "user", "content": "PC에 메모.txt 저장해줘"}],
        "tier": "plus", "device_id": DEVICE, "stream": 1,
    }).encode("utf-8")

    async def _call():
        res = await routes.api_orchestration(req)
        body = b""
        async for chunk in res.body_iterator:
            body += chunk.encode() if isinstance(chunk, str) else chunk
        return [json.loads(line) for line in body.splitlines() if line.strip()]

    frames = asyncio.run(_call())
    kinds = [f.get("kind") for f in frames if f.get("type") == "progress"]
    assert kinds == ["tool_started", "tool_failed"]
    delta = "".join(f["text"] for f in frames if f.get("type") == "delta")
    done = [f for f in frames if f.get("type") == "done"][-1]
    assert delta == lane.PC_WORK_FAILED_TEXTS["write"]
    assert done["turn_status"] == "failed"
    assert done["error_code"] == lane.PC_WORK_FAILED_CODE
    assert "했습니다" not in delta


def test_confirmation_followup_offers_the_write_tool_on_yes():
    assert lane.confirmation_followup(
        [{"role": "user", "content": "PC에 notes.txt 저장해줘"},
         {"role": "assistant", "content": "`notes.txt` 파일을 저장할까요?"},
         {"role": "user", "content": "네"}],
        "네",
    ) == "`notes.txt` 파일을 저장할까요?"
    assert lane.confirmation_followup([{"role": "assistant", "content": "안녕하세요"}], "네") is None
    context = {
        "pc_tools": {
            "device_id": DEVICE,
            "allowed_scopes": ["files_list", "files", "files_write", "browser"],
        },
    }
    without = {tool.name for tool in pc_tools_for_context(context, "네")}
    with_confirmation = {
        tool.name for tool in pc_tools_for_context(
            context, "네", confirmation_text="`notes.txt` 파일을 저장할까요?",
        )
    }
    assert "files_write" not in without
    assert "files_write" in with_confirmation
